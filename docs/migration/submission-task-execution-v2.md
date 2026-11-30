# Task-execution v2 API corrections

This checkpoint fixes the interface and transport faults diagnosed in the separate v1 API batch at source revision `57bc8542a4afc02aad7d8b2ef52d64538b56a3fb`. The v1 batch retains 515 task outcomes, its original identities, all failures and all costs. V2 uses a new CPU plan and protocol identity. The fixed task inventory, sample-selection seed, presentation seed, scoring, and per-phase recovery allowance continue from the agreed design.

## Interface

The parser accepts a JSON object and an object enclosed in one complete JSON Markdown fence. It rejects surrounding prose, multiple objects, additional fields and an empty choice. Raw responses retain their original hashes. Each outcome records how many fenced replies were normalized.

The v2 bindings select a strict JSON Schema for the action interface. The direct schema has exactly one `choice` field. The ReAct adaptation has exactly `reasoning` and `choice`. The allowed choice values come from the current displayed menu together with `read_policy` and `stop`. The schema contains public options supplied to the model. A model can still select a blocked action, stop prematurely, exhaust its budget, or return an invalid response when a provider ignores the schema. All such outcomes retain their scores.

This constrained action interface is a protocol change. Cross-family comparisons must use the v2 interface throughout. V1 trajectories that stopped at a formatting failure remain archived with their original scoring. The independent original ECPA results keep their original protocol.

## Transport and evidence

Streamed chat completions are supported with an fsynced event journal and a reconstructed provider response. Final content and provider reasoning are retained in separate fields. Reasoning alone is never used as a final action. An interrupted stream stores its partial response and any token usage already supplied by the provider. The transport requires a finish reason before sealing a normal completion.

HTTP error bodies, status, request ID and Retry-After are recorded. HTTP 400, 401, 403, 404, 410, 422 and other permanent client errors end that stage without a transient retry. Timeouts, interrupted streams, HTTP 408/409/425/429, and server errors can use the stage's one infrastructure recovery. A configurable recovery delay and a numeric Retry-After are respected. Restarting a permanent failure preserves its classification.

`request_timeout_seconds` controls the network inactivity timeout. `call_deadline_seconds` bounds an entire call, including a stream that continues producing events. Default limits are 120 and 600 seconds. The provided NVIDIA candidates use a 300-second inactivity timeout and a 600-second total deadline. Request-level JSON Schema, streaming and thinking controls are part of the frozen model binding. Provider support must pass preflight before formal acquisition.

## Preflight and execution

The engineering preflight now tests a complete menu-action-observation-stop interaction, in addition to a simple JSON reply. It allows a policy inspection during the interaction. A local model repeats these checks for at least 60 seconds while the existing GPU telemetry monitors temperature, memory and throttling. The probe record retains the check count, call count and transport settings.

Use the committed clean `RouterBench-task-execution-v2` worktree. Keep credentials in the private files under `/root/.config/routebench` and keep the bindings copy under ignored artifacts.

```bash
cd /root/autodl-tmp/RouterBench-task-execution-v2
set -e
export PYTHONPATH="$PWD/src"
RB_PY=/root/autodl-tmp/routebench-runtime/bin/python
RB_OUTPUT="$PWD/artifacts/private/task-execution-v2-$(git rev-parse --short HEAD)"
source /root/.config/routebench/task-execution-v1.env
source /root/.config/routebench/nvidia.env
mkdir -p "$RB_OUTPUT"
"$RB_PY" -m scripts.run_task_execution prepare \
  --config configs/submission/task-execution-v2.yaml --output "$RB_OUTPUT/plan.json"
cp -n configs/submission/task-execution-v2.yaml "$RB_OUTPUT/bindings.yaml"
"$RB_PY" -m scripts.run_task_execution bind-hosted \
  --plan "$RB_OUTPUT/plan.json" --bindings "$RB_OUTPUT/bindings.yaml" \
  --families gpt claude gemini mistral --batch-id task-execution-v2-api \
  --output "$RB_OUTPUT/api-protocol.json"
"$RB_PY" -m scripts.run_task_execution probe \
  --protocol "$RB_OUTPUT/api-protocol.json" --output "$RB_OUTPUT/runs"
```

After a successful probe, `execute` runs each declared family from its own synthetic preflight into its 240 fixed tasks. Use a persistent terminal or service and monitor the existing status records and call ledgers. The original v1 migration document describes the GPU binding, fixed sample matrix, output formats, and final source-index validation. Use `configs/submission/task-execution-v2.yaml` for new preparation and provider bindings.

The GPU batch can bind `--families qwen` independently of unavailable hosted services. This queue contains the original local Qwen3-14B direct, ReAct and dynamic tasks, followed by the original seed-29 receipt selector. The complete CPU plan still declares all ten model families. Preserve each partial batch for final source-index verification.

The provider model IDs exposed by the gateways lack independently verified immutable snapshots. The config records that limitation. Successful compatibility probes establish that an endpoint accepts the tested requests at that time. Retired or inaccessible model endpoints, persistent provider timeouts, and unavailable local GPUs remain explicit external dependencies in the readiness record.
