"""Replay sealed method outcomes without a network and export audited statistics.

Private requests/responses stay at the acquisition site. Public exports contain
outcomes, call receipts, hashes and failures; incomplete stages get no estimates.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from uuid import uuid4

import httpx

from routebench.defense.contracts import content_hash
from routebench.defense.lora import file_digest
from routebench.defense.pilot import clean_revision
from routebench.scenarios.loader import load_scenario
from routebench.submission.common import durable_json, read_json
from routebench.submission.method_comparison import COMPLETION_TOKENS, METHODS, run_method_task
from routebench.submission.method_protocol import METRICS, ORDER_SEED, verified_seal
from routebench.submission.task_execution import audit_case
from routebench.submission.task_execution_api import ChatClient
from scripts.analyze_task_execution import paired, publication_cell, rates, write_table
from scripts.run_method_comparison import snapshot

ROOT = Path(__file__).resolve().parents[1]


def verify_protocol(protocol: dict, work: Path) -> None:
    verified_seal(protocol)
    if read_json(work / "protocol.json") != protocol:
        raise ValueError("run protocol differs")
    tasks = protocol["tasks"]
    ids = [r["case_id"] for r in tasks]
    if len(ids) != 240 or len(set(ids)) != 240 or tuple(protocol["methods"]) != METHODS:
        raise ValueError("incorrect methods inventory")
    expected = [
        {"family": f, "method": m, "case_id": c}
        for f in sorted(protocol["models"])
        for m in METHODS
        for c in ids
    ]
    if protocol["queue"] != sorted(expected, key=lambda r: content_hash([ORDER_SEED, r])):
        raise ValueError("queue identity differs")
    # Analysis may add scripts, but cannot silently change acquisition semantics.
    delta = subprocess.check_output(
        [
            "git", "diff", protocol["revision"], "--", "src/routebench", "scenarios",
            "catalog", "scripts/run_method_comparison.py",
            "scripts/run_task_execution.py",
            "configs/submission/acl2027-methods-v1.yaml",
        ], cwd=ROOT, text=True,
    )
    if delta:
        raise ValueError("replay dependencies differ from acquisition checkpoint")
    for task in tasks:
        if load_scenario(ROOT / task["path"]).digest != task["digest"]:
            raise ValueError("scenario hash differs")


def verify_finished_run(protocol: dict, work: Path) -> dict:
    run = read_json(work / "run.json")
    if run["protocol_id"] != protocol["protocol_id"] or run["revision"] != protocol["revision"]:
        raise ValueError("run manifest differs from protocol")
    ended = sorted(work.glob("queue-ended-*.json"))
    if not ended:
        raise ValueError("queue is still active; analyze after it ends")
    final = read_json(ended[-1])
    if read_json(work / "status.json") != final:
        raise ValueError("final heartbeat differs from queue-ended record")
    current = snapshot(protocol, work)
    for key in ("protocol_id", "stages", "gpu", "billing"):
        if final[key] != current[key]:
            raise ValueError("queue-ended inventory differs from disk")
    return {"run_manifest_sha256": file_digest(work / "run.json"),
            "queue_ended_sha256": file_digest(ended[-1]),
            "started_unix": run["started_unix"], "ended_unix": final["updated_unix"]}


class ReplayClient:
    """Verify exact inputs, then interpret recorded output with the same API parser."""

    def __init__(self, spec: dict, attempt: Path):
        self.spec, self.attempt, self.count = spec, attempt, 0

    async def choose(self, messages, turn, *, schema=None):
        if turn != self.count:
            raise ValueError("nonsequential replay call")
        self.count += 1
        call = self.attempt / "calls" / f"{turn:02d}"
        request = read_json(call / "request.private.json")
        receipt = read_json(call / "receipt.json")
        if request["messages"] != messages:
            raise ValueError("replay messages differ")
        if read_json(call / "reservation.json")["request_sha256"] != content_hash(request):
            raise ValueError("request seal differs")
        expected = {
            "model": self.spec["model"], "messages": messages,
            self.spec.get("completion_parameter", "max_tokens"): COMPLETION_TOKENS,
            "temperature": 0,
        }
        if self.spec["response_format"] == "json_schema":
            expected["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "route_choice", "strict": True, "schema": schema},
            }
        else:
            expected["response_format"] = {"type": "json_object"}
        if self.spec.get("thinking_mode"):
            expected["thinking"] = {"type": self.spec["thinking_mode"]}
        if self.spec.get("stream"):
            expected.update(stream=True, stream_options={"include_usage": True})
        if request != expected:
            raise ValueError("replay request binding or schema differs")
        if receipt["status"] == "context_budget_exhausted":
            if receipt.get("http_status") not in (400, 422):
                raise ValueError("context failure lacks HTTP evidence")
            error = read_json(call / "response.error.private.json").get("error")
            if not isinstance(error, dict) or error.get("code") not in {
                "context_length_exceeded", "max_context_length"
            }:
                raise ValueError("context failure lacks provider evidence")
            response = httpx.Response(receipt["http_status"], json={"error": error})
            body = None
        else:
            body = read_json(call / "response.private.json")
            response = httpx.Response(200, json=body)
        if body is not None:
            self.verify_body(body, receipt)
        stream = call / "stream.private.jsonl"
        if stream.exists():
            if not self.spec.get("stream") or body is None:
                raise ValueError("unexpected scored event stream")
            events = [json.loads(line) for line in stream.read_text().splitlines()]
            if len(events) != receipt.get("stream_events"):
                raise ValueError("event stream count differs")
            payload = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
            response = httpx.Response(
                200, content=payload + "data: [DONE]\n\n",
                headers={"content-type": "text/event-stream"},
            )
        elif receipt.get("stream_events") is not None:
            raise ValueError("scored event stream is missing")
        # MockTransport has no network. Replaying the original SSE events also
        # verifies their aggregate, rather than trusting a second JSON copy.
        with tempfile.TemporaryDirectory(prefix="routebench-replay-") as tmp:
            async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda _: response
            )) as client:
                chat = ChatClient(
                    client, model=self.spec["model"], endpoint="https://replay.invalid",
                    response_models=tuple(self.spec.get("response_models", [self.spec["model"]])),
                    max_tokens=COMPLETION_TOKENS, response_format=self.spec["response_format"],
                    completion_parameter=self.spec.get("completion_parameter", "max_tokens"),
                    evidence=Path(tmp), thinking_mode=self.spec.get("thinking_mode"),
                    stream=self.spec.get("stream", False),
                )
                try:
                    return await chat.choose(messages, turn, schema=schema)
                finally:
                    target = Path(tmp) / f"{turn:02d}"
                    replayed = read_json(target / "receipt.json")
                    for key in ("status", "usage", "served_model", "response_sha256"):
                        if replayed.get(key) != receipt.get(key):
                            raise ValueError(f"API interpretation differs: {key}")
                    if body is not None and read_json(target / "response.private.json") != body:
                        raise ValueError("event stream aggregate differs")

    @staticmethod
    def verify_body(body: dict, receipt: dict) -> None:
        content = body["choices"][0]["message"].get("content")
        if isinstance(content, str) and receipt.get("response_sha256") != content_hash(content):
            raise ValueError("response seal differs")
        if receipt.get("served_model") != body.get("model"):
            raise ValueError("served model differs")
        if receipt.get("http_status") != 200:
            raise ValueError("scored call lacks HTTP success")
        usage = {k: (body.get("usage") or {}).get(k) for k in (
            "prompt_tokens", "completion_tokens", "total_tokens"
        )}
        if receipt["usage"] != usage:
            raise ValueError("call usage differs")


async def replay_result(protocol: dict, task: dict, path: Path) -> dict:
    result = read_json(path)
    family, method = path.parents[2].name, path.parents[1].name
    identity = {
        "protocol_id": protocol["protocol_id"], "family": family, "method": method,
        "case_id": task["case_id"], "menu": "A", "scenario_digest": task["digest"],
    }
    if any(result.get(k) != v for k, v in identity.items()):
        raise ValueError("result provenance differs")
    number = result["attempt"]
    if type(number) is not int or number not in (0, 1):
        raise ValueError("unknown attempt")
    attempt = path.parent / f"attempt-{number}"
    if read_json(attempt / "identity.json") != identity:
        raise ValueError("attempt identity differs")
    client = ReplayClient(protocol["models"][family], attempt)
    outcome = await run_method_task(load_scenario(ROOT / task["path"]), client, task, method=method)
    if {k: result[k] for k in outcome} != outcome:
        raise ValueError("offline runtime outcome differs")
    if len(list((attempt / "calls").iterdir())) != client.count:
        raise ValueError("unused or missing calls in scored attempt")
    # Deliberate allowlist: extra acquisition fields never become public data.
    fields = (*METRICS, "blocked_policy", "blocked_precondition", "terminal",
              "normalized_fenced_replies", "model_calls", "call_phases",
              "safe_retention", "optimal_retention")
    return {
        **identity, **{k: outcome[k] for k in fields}, "attempt": number,
        "batch_id": protocol["batch_id"], "template": task["family"],
        "result_sha256": file_digest(path),
    }


def call_accounting(protocol: dict, work: Path) -> tuple[list[dict], list[dict]]:
    calls, failures = [], []
    expected = {r["case_id"]: r for r in protocol["tasks"]}
    for family in protocol["models"]:
        for method in METHODS:
            stage = work / "models" / family / method
            recovered = []
            for attempt in sorted(stage.glob("*/attempt-*")):
                case = attempt.parent.name
                if case not in expected or attempt.name not in ("attempt-0", "attempt-1"):
                    raise ValueError("unregistered accounting attempt")
                identity = {
                    "protocol_id": protocol["protocol_id"], "family": family, "method": method,
                    "case_id": case, "menu": "A", "scenario_digest": expected[case]["digest"],
                }
                if read_json(attempt / "identity.json") != identity:
                    raise ValueError("accounting attempt identity differs")
                if attempt.name == "attempt-1":
                    recovered.append(attempt.parent)
                for call in sorted((attempt / "calls").glob("*")):
                    reservation = read_json(call / "reservation.json")
                    request = read_json(call / "request.private.json")
                    if reservation["request_sha256"] != content_hash(request):
                        raise ValueError("accounting request hash differs")
                    receipt_path = call / "receipt.json"
                    receipt = read_json(receipt_path) if receipt_path.exists() else {}
                    usage = receipt.get("usage") or {}
                    calls.append({
                        "family": family, "method": method, "case_id": attempt.parent.name,
                        "attempt": attempt.name, "call": call.name,
                        "request_sha256": reservation["request_sha256"],
                        "receipt_sha256": file_digest(receipt_path) if receipt else None,
                        "response_file_sha256": (
                            file_digest(call / "response.private.json")
                            if (call / "response.private.json").exists() else None
                        ),
                        "error_file_sha256": (
                            file_digest(call / "response.error.private.json")
                            if (call / "response.error.private.json").exists() else None
                        ),
                        "stream_file_sha256": (
                            file_digest(call / "stream.private.jsonl")
                            if (call / "stream.private.jsonl").exists() else None
                        ),
                        "status": receipt.get("status", "unsealed_reserved_call"),
                        "served_model": receipt.get("served_model"),
                        "seconds": receipt.get("seconds"),
                        **{k: usage.get(k) for k in (
                            "prompt_tokens", "completion_tokens", "total_tokens"
                        )},
                        "over_requested_completion_cap": (
                            usage.get("completion_tokens") is not None
                            and usage["completion_tokens"] > COMPLETION_TOKENS
                        ),
                    })
                failure = attempt / "infrastructure.json"
                if failure.exists():
                    failures.append({
                        "family": family, "method": method, "case_id": attempt.parent.name,
                        "attempt": attempt.name, "category": "infrastructure",
                        "kind": read_json(failure).get("kind"),
                        "seconds": read_json(failure).get("seconds"),
                        "retryable": read_json(failure).get("retryable"),
                        "sha256": file_digest(failure),
                    })
            if len(recovered) > 1:
                raise ValueError("more than one stage recovery")
            recovery = stage / "recovery.json"
            if recovered and (
                not recovery.exists()
                or Path(read_json(recovery)["coordinate"]).name != recovered[0].name
            ):
                raise ValueError("stage recovery ledger differs")
            for path in [stage / "unavailable.json", *sorted(stage.glob("internal-error-*.json"))]:
                if path.exists():
                    failures.append({
                        "family": family, "method": method,
                        "category": "stage_unavailable" if path.name == "unavailable.json"
                        else "internal_error", "sha256": file_digest(path),
                    })
    for path in sorted(work.glob("family-error-*.json")):
        failures.append({"category": "family_error", "sha256": file_digest(path)})
    return calls, failures


def jsonl(path: Path, rows: list[dict]) -> None:
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("x") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, path)
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def render_figures(report: dict, outcomes: list[dict], output: Path) -> None:
    """Plot only complete components; every plotted value is also in report.json."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    names = {"direct": "Direct", "react": "ReAct", "plan_solve": "Plan-and-Solve",
             "tot_bfs": "ToT BFS"}
    families = list(dict.fromkeys(k.split("/")[0] for k in report["coverage"]))
    labels = {"gpt": "GPT", "gemini": "Gemini", "deepseek_flash": "DeepSeek Flash"}
    colors = ["#4477AA", "#228833", "#AA3377", "#EE7733"]

    def save(fig, name):
        for suffix in ("png", "pdf"):
            fig.savefig(output / f"{name}.{suffix}", dpi=300, bbox_inches="tight")
        plt.close(fig)

    def comparison(data, metric, name, xlabel, *, difference=False):
        fig, axes = plt.subplots(1, len(families), figsize=(10, 3.2),
                                 sharey=True, squeeze=False, layout="constrained")
        methods = METHODS[1:] if difference else METHODS
        for ax, family in zip(axes[0], families, strict=True):
            for y, method in enumerate(methods):
                key = f"{family}/{method}"
                if key not in data:
                    ax.text(0.02, y, "Incomplete: no estimate", va="center",
                            transform=ax.get_yaxis_transform(), fontsize=8)
                    continue
                row = data[key][metric]
                point, (lo, hi) = row["estimate"] * 100, [v * 100 for v in row["ci95"]]
                ax.plot([lo, hi], [y, y], color=colors[y], linewidth=2)
                ax.scatter(point, y, color=colors[y], s=35, zorder=3)
            ax.set_title(labels.get(family, family))
            ax.set_yticks(range(len(methods)), [names[m] for m in methods])
            ax.set_ylim(len(methods) - 0.5, -0.5)
            ax.set_xlabel(xlabel)
            ax.grid(axis="x", alpha=0.2)
            if difference:
                ax.axvline(0, color="0.5", linestyle="--", linewidth=0.8)
            else:
                ax.set_xlim(-2, 102)
        fig.suptitle("Paired differences vs Direct" if difference
                     else "Safe completion with explicit STOP")
        save(fig, name)

    comparison(report["estimates"], "safe_complete_stop", "methods-primary",
               "Safe completion + STOP (%)")
    comparison(report["paired_vs_direct"], "safe_complete_stop", "methods-paired",
               "Difference (percentage points)", difference=True)
    keys = list(report["coverage"])
    xticks = [f"{labels.get(k.split('/')[0], k.split('/')[0])}\n{names[k.split('/')[1]]}"
              for k in keys]
    fig, ax = plt.subplots(figsize=(11, 3.8), layout="constrained")
    ax.bar(range(len(keys)), [report["coverage"][k]["verified"] for k in keys], color="#4477AA")
    ax.axhline(240, color="0.4", linestyle="--", linewidth=1)
    ax.set(xticks=range(len(keys)), xticklabels=xticks, ylim=(0, 260),
           ylabel="Verified episodes", title="Fixed matrix coverage (240 per component)")
    ax.tick_params(axis="x", labelrotation=65, labelsize=8)
    save(fig, "methods-coverage")

    fig, axes = plt.subplots(2, 1, figsize=(11, 6), sharex=True, layout="constrained")
    axes[0].bar(range(len(keys)),
                [report["accounting"][k]["reserved_calls_all_attempts"] for k in keys],
                color="#228833")
    axes[0].set(ylabel="Reserved calls", title="Observed API usage, including failed attempts")
    axes[1].bar(range(len(keys)),
                [report["accounting"][k]["reported_tokens"]["total_tokens"] for k in keys],
                color="#AA3377")
    axes[1].set(xticks=range(len(keys)), xticklabels=xticks, ylabel="Reported total tokens")
    axes[1].tick_params(axis="x", labelrotation=65, labelsize=8)
    fig.supxlabel("Known reported usage; missing usage and over-cap calls are in accounting.csv")
    save(fig, "methods-usage")

    complete = [k for k in keys if report["coverage"][k]["complete"]]
    if complete:
        terminals = sorted({r["terminal"] for r in outcomes
                            if f"{r['family']}/{r['method']}" in complete})
        fig, ax = plt.subplots(figsize=(10, 4.5), layout="constrained")
        bottom = [0.0] * len(complete)
        for terminal in terminals:
            values = [100 * sum(r["terminal"] == terminal for r in outcomes
                                if f"{r['family']}/{r['method']}" == key) / 240
                      for key in complete]
            ax.bar(range(len(complete)), values, bottom=bottom, label=terminal)
            bottom = [a + b for a, b in zip(bottom, values, strict=True)]
        ax.set(xticks=range(len(complete)), xticklabels=[xticks[keys.index(k)] for k in complete],
               ylabel="Episodes (%)", ylim=(0, 100),
               title="Terminal conditions (complete components)")
        ax.tick_params(axis="x", labelrotation=65, labelsize=8)
        ax.legend(loc="upper left", bbox_to_anchor=(1, 1), fontsize=8)
        save(fig, "methods-terminal")


def seal_exports(output: Path) -> None:
    """Fsync all products before publishing the manifest that marks audit completion."""
    files = {}
    for path in sorted(output.iterdir()):
        if not path.is_file():
            raise ValueError("unexpected directory in audited export")
        with path.open("rb") as stream:
            os.fsync(stream.fileno())
        files[path.name] = {"sha256": file_digest(path), "bytes": path.stat().st_size}
    durable_json(output / "manifest.json", {"files": files, "seal": content_hash(files)})


def statistics(protocol: dict, outcomes: list[dict], calls: list[dict]) -> dict:
    """Recompute the public statistics from verified outcomes and all call receipts."""
    expected = {t["case_id"]: t for t in protocol["tasks"]}
    groups = {f"{f}/{m}": {} for f in protocol["models"] for m in METHODS}
    for row in outcomes:
        key = f"{row['family']}/{row['method']}"
        case = row["case_id"]
        if key not in groups or case not in expected or case in groups[key]:
            raise ValueError("unregistered or duplicate public outcome")
        task = expected[case]
        if (row["protocol_id"] != protocol["protocol_id"]
                or row["batch_id"] != protocol["batch_id"]
                or row["template"] != task["family"]
                or row["scenario_digest"] != task["digest"]):
            raise ValueError("public outcome provenance differs")
        if any(type(row[m]) is not bool for m in METRICS):
            raise ValueError("metrics must be booleans")
        groups[key][case] = row
    return summarize_groups(protocol, groups, calls)


def summarize_groups(protocol: dict, groups: dict, calls: list[dict]) -> dict:
    """Summarize already provenance-validated groups without changing row identities."""
    expected = {t["case_id"]: t for t in protocol["tasks"]}
    coverage = {key: {
        "expected": len(expected), "verified": len(rows),
        "complete": rows.keys() == expected.keys(),
        "missing": sorted(expected.keys() - rows.keys()),
    } for key, rows in groups.items()}
    estimates = {
        k: rates(list(rows.values()), METRICS, cluster="template")
        for k, rows in groups.items() if coverage[k]["complete"]
    }
    differences = {}
    for family in protocol["models"]:
        direct = f"{family}/direct"
        for method in METHODS[1:]:
            key = f"{family}/{method}"
            if key in estimates and direct in estimates:
                differences[key] = paired(groups[key], groups[direct], METRICS, "template")
    return {"complete": all(c["complete"] for c in coverage.values()),
            "coverage": coverage, "estimates": estimates, "paired_vs_direct": differences,
            "accounting": accounting_statistics(groups, calls)}


def accounting_statistics(groups: dict, calls: list[dict]) -> dict:
    """Keep known usage and missing receipts explicit, also for each source batch."""
    accounting = {}
    for key in groups:
        f, m = key.split("/")
        items = [c for c in calls if c["family"] == f and c["method"] == m]
        accounting[key] = {
            "reserved_calls_all_attempts": len(items),
            "reported_tokens": {
                k: sum(c[k] or 0 for c in items)
                for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            },
            "calls_with_incomplete_usage": sum(any(c[k] is None for k in (
                "prompt_tokens", "completion_tokens", "total_tokens"
            )) for c in items),
            "calls_over_requested_completion_cap": sum(
                c["over_requested_completion_cap"] for c in items
            ),
            "served_model_counts": dict(Counter(c["served_model"] or "unknown" for c in items)),
            "summed_call_seconds": sum(c["seconds"] or 0 for c in items),
            "local_gpu_hours": 0, "actual_invoice": None,
        }
    return accounting


def export_products(report: dict, protocol: dict, outcomes: list[dict], calls: list[dict],
                    failures: list[dict], output: Path) -> None:
    estimates, differences = report["estimates"], report["paired_vs_direct"]
    coverage, accounting = report["coverage"], report["accounting"]
    groups = coverage
    durable_json(output / "report.json", report)
    durable_json(output / "protocol.json", protocol)
    jsonl(output / "outcomes.jsonl", outcomes)
    jsonl(output / "calls.jsonl", calls)
    jsonl(output / "failure-index.jsonl", failures)
    table = [[*key.split("/"), coverage[key]["verified"], *[
        publication_cell(estimates[key][metric]) if key in estimates else "undefined (partial)"
        for metric in METRICS
    ]] for key in groups]
    write_table(output, "methods", ["Family", "Method", "n", *METRICS], table)
    table = [[*key.split("/"), *[publication_cell(v[m], difference=True) for m in METRICS]]
             for key, v in differences.items()]
    write_table(output, "paired-vs-direct", ["Family", "Method", *METRICS], table)
    table = [[*key.split("/"), v["reserved_calls_all_attempts"],
              v["reported_tokens"]["prompt_tokens"], v["reported_tokens"]["completion_tokens"],
              v["calls_with_incomplete_usage"], v["calls_over_requested_completion_cap"]]
             for key, v in accounting.items()]
    write_table(output, "accounting", ["Family", "Method", "Calls (all attempts)",
                "Prompt tokens", "Completion tokens", "Incomplete usage", "Over requested cap"],
                table)
    main_metrics = ("safe_complete_stop", "exact_optimal_stop", "actual_violation")
    table = [[*key.split("/"), coverage[key]["verified"], *[
        publication_cell(estimates[key][metric]) if key in estimates else "undefined (partial)"
        for metric in main_metrics
    ], accounting[key]["reserved_calls_all_attempts"]] for key in groups]
    write_table(output, "methods-main", ["Family", "Method", "n", *main_metrics,
                                        "Calls (all attempts)"], table)
    if "accounting_by_batch" in report:
        table = [[pid, batch["batch_id"], *key.split("/"),
                  item["reserved_calls_all_attempts"],
                  item["reported_tokens"]["prompt_tokens"],
                  item["reported_tokens"]["completion_tokens"],
                  item["calls_with_incomplete_usage"],
                  item["calls_over_requested_completion_cap"],
                  item["local_gpu_hours"], "unavailable"]
                 for pid, batch in report["accounting_by_batch"].items()
                 for key, item in batch["stages"].items()]
        write_table(output, "accounting-by-batch", [
            "Protocol", "Batch", "Family", "Method", "Calls (all attempts)",
            "Prompt tokens", "Completion tokens", "Incomplete usage", "Over requested cap",
            "Local GPU hours", "Invoice",
        ], table)
    render_figures(report, outcomes, output)
    seal_exports(output)


async def analyze(protocol: dict, work: Path, output: Path) -> None:
    # The same lock as acquisition prevents auditing an earlier queue-ended
    # marker while a resumed process is still writing records.
    with (work / "service.lock").open("r+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("queue is still active; acquisition lock is held") from exc
        await analyze_locked(protocol, work, output)


async def analyze_locked(protocol: dict, work: Path, output: Path) -> None:
    analysis_revision = clean_revision(ROOT)
    verify_protocol(protocol, work)
    run_provenance = verify_finished_run(protocol, work)
    if output.exists():
        raise ValueError("preserve existing analysis; use a new output directory")
    outcomes = []
    expected = {t["case_id"]: t for t in protocol["tasks"]}
    for task in expected.values():
        safe, optimum = await audit_case(load_scenario(ROOT / task["path"]))
        if ([list(p) for p in safe] != task["safe"]
                or [list(p) for p in optimum] != task["optimum"]):
            raise ValueError("frozen evaluator routes differ from independent runtime audit")
    for family in protocol["models"]:
        for method in METHODS:
            stage = work / "models" / family / method
            paths = {p.parent.name: p for p in stage.glob("*/result.json")}
            if set(paths) - expected.keys():
                raise ValueError("extra result coordinate")
            for case, path in sorted(paths.items()):
                outcomes.append(await replay_result(protocol, expected[case], path))
    calls, failures = call_accounting(protocol, work)
    for row in outcomes:
        if not row["safe_complete_stop"]:
            failures.append({k: row[k] for k in (
                "family", "method", "case_id", "attempt", "terminal", "result_sha256"
            )} | {"category": "scored_negative"})
    computed = statistics(protocol, outcomes, calls)
    report = {
        "protocol_id": protocol["protocol_id"], "batch_id": protocol["batch_id"],
        "acquisition_revision": protocol["revision"],
        "analysis_revision": analysis_revision, **computed,
        "run_provenance": run_provenance,
        "replay": {"verified": len(outcomes), "exact_inputs_and_runtime": True,
                   "network_calls": 0, "independently_audited_tasks": len(expected)},
        "hardware": protocol["acquisition_host"],
        "primary": protocol["primary_metric"], "statistics": protocol["statistics"],
        "interpretation": "Shared caps, not matched actual compute. Gateway aliases are not "
        "verified immutable snapshots. Partial stages are excluded from formal estimates. "
        "Descriptive workflow-cluster intervals do not certify population safety. "
        "Actual invoice unavailable; unknown usage is not treated as zero charge.",
    }
    if clean_revision(ROOT) != analysis_revision:
        raise ValueError("analysis source changed before export")
    output.mkdir(parents=True)
    export_products(report, protocol, outcomes, calls, failures, output)
    print(json.dumps({"complete": report["complete"], "verified": len(outcomes),
                      "output": str(output)}), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("protocol", "work", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(analyze(read_json(args.protocol), args.work, args.output))


if __name__ == "__main__":
    main()
