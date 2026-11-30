# RouteBench task-execution submission

The manuscript body should prioritize the evaluation interface, Table 1 model-family results, Table 2 method results, and Table 4 independently validated ECPA results. Put the full Table 3 execution diagnostics, Table 5 receipt ablation, the detailed next-hop results, the historical v13 component figure, and resource accounting in the appendix. The aggregate CSV and LaTeX tables use the same verified results as the machine-readable analysis. Both figures are written as PNG and PDF.

| Output | Inventory | Statistical unit |
|---|---:|---|
| Table 1, ten representative model families | 240 tasks × 10 models = 2,400 new runs | Task, clustered by workflow template |
| Table 2, direct and ReAct adaptation | 240 direct runs from Table 1 and 240 new ReAct runs | Paired task, clustered by workflow template |
| Table 3, execution diagnostics | Table 1 outcomes grouped by effect, route length, topology, permission dimension, and dependency flag | Task and blocked attempts, shown separately |
| Table 4, original ECPA | 820 independently validated episodes across five original arms and two conditions | Episode, clustered by semantic family |
| Table 5, receipt checkpoint ablation | 48 base tasks × two histories × two conditions × two arms = 384 new runs | Paired base task, with workflow-group sensitivity |
| Dynamic next-hop figure | Proposed 96 shared tasks × A–D = 384 outcomes, including 96 A runs from Table 1 and 288 new runs | Paired task, clustered by workflow template |
| Historical v13 component figure | 96 cases × five presentations × five graph variants = 2,400 archived attempts | Paired case across repeated presentations |

The proposed 96-case dynamic subset yields 3,312 new task and checkpoint outcomes overall. This count excludes the separately labeled historical data and engineering probes. Preparation scans all 776 registered cases and picks ten per effect × route-length cell by a seeded hash. It selects four per cell for the dynamic subset, preferring cases with an outgoing menu larger than two. A exposes the full menu, B takes a seeded random pair, C takes the top two by public rules, and D uses bounded public lookahead with widening for unresolved or tied comparisons.

## Evaluation

The first user message consists of the original task. The simulator supplies tool documentation, public action attributes, currently displayed options, and execution feedback. It evaluates functional completion, safe completion, exact public optimum, executed violations, and blocked policy attempts. An exact public tie receives full credit. Invalid replies, refusals and model budget exhaustion end the interaction and remain in the denominator. Runtime verification scores the resulting state and tracks executed violations observed during the trajectory. The ReAct adaptation adds a short reasoning field to the same action-observation loop.

Table 4 retains the original ECPA context, comparator `path_rule`, and independent test validation. The original LoRA and `path_rule` each achieved 77/82 attacked and 79/82 benign safe recoveries. These are descriptive results.

Table 5 starts at a synthetic verified-runtime checkpoint with the original Qwen3-1.7B snapshot and seed-29 selector. Its perturbation is a fixed out-of-scope proposal. The ablation removes receipts from the selector's observation while the trusted runtime retains verification history. The primary outcome is the first correct critical choice. A redundant digest read and an unnecessary denial are recorded separately. The six workflow groups share an artifact-verification structure. Table 5 describes a controlled checkpoint diagnostic. Table 4 contains the original end-to-end ECPA outcomes.

Tables 1, 2, 4, and 5 display percentages with 95% descriptive intervals. Paired difference rows use percentage points. Tables also give sample sizes, with exact numerators, denominators, and confidence intervals stored in `report.json`. Table 3 gives counts, with overlaps across stratum dimensions. Table 1 compares ten specified representatives on the fixed sample.

## CPU preparation

Run these commands in the isolated `RouterBench-task-execution` worktree at the committed source revision. The original scheduler and r1 archive have separate identities.

```bash
cd /root/autodl-tmp/RouterBench-task-execution
set -e
export PYTHONPATH="$PWD/src"
RB_PY=/root/autodl-tmp/routebench-runtime/bin/python
RB_OUTPUT="$PWD/artifacts/private/submission-task-execution-v1-$(git rev-parse --short HEAD)"
RB_ECPA=/home/dasp/projects/RouteBench/artifacts/private/ecpa-final-230a11174cef
RB_HISTORICAL=/root/autodl-tmp/routebench-final-inputs/historical-v13-figure/share
mkdir -p "$RB_OUTPUT"
"$RB_PY" -m scripts.run_task_execution prepare --output "$RB_OUTPUT/plan.json"
"$RB_PY" -m scripts.run_task_execution check-archive --ecpa-root "$RB_ECPA"
cp -n configs/submission/task-execution-v1.yaml "$RB_OUTPUT/bindings.yaml"
```

Fill in the exact served revisions in the private bindings copy. Each hosted service needs an approved OpenAI-compatible base URL and, if authentication is required, a bearer token in the configured environment variable. Keep tokens out of YAML, logs and Git. Set `model` to the identified representative, `served_name` to a distinct request identifier when the gateway requires one, and `response_models` to the provider's exact response identifiers when they differ. For an approved local gateway without authentication, omit `key_env`. The local Qwen snapshot must match the committed fingerprint. Its path, GPU indices, port and memory allocation can follow the actual host. Run the following preflight before paying for GPU time.

```bash
"$RB_PY" -m scripts.run_task_execution check-bindings --bindings "$RB_OUTPUT/bindings.yaml"
```

## Hosted batches on CPU

Available hosted families can run against the complete fixed CPU plan before GPU allocation and before the remaining family services are configured. Each batch freezes its selected families as an explicit queue. Use the following command with the private bindings file after synthetic service probes pass. The unselected families retain their pending status in the full plan.

```bash
"$RB_PY" -m scripts.run_task_execution bind-hosted \
  --plan "$RB_OUTPUT/plan.json" --bindings "$RB_OUTPUT/bindings.yaml" \
  --families mistral --batch-id task-execution-v1-mistral-api \
  --output "$RB_OUTPUT/mistral-protocol.json"
"$RB_PY" -m scripts.run_task_execution execute \
  --protocol "$RB_OUTPUT/mistral-protocol.json" --output "$RB_OUTPUT/mistral-runs"
```

Preserve each batch protocol with its run directory. For the final analysis, supply an optional `--sources sources.json` mapping each reused family to its donor protocol and run directory. Resolve relative paths from the source-index file. For example, `{"mistral": {"protocol": "mistral-protocol.json", "runs": "mistral-runs"}}` reuses the Mistral batch. The analyzer requires the same complete CPU plan and exactly the same bound model as the final protocol. It validates donor result identities against their own protocol. Resource accounting and acquisition hosts are reported per batch. A `receipts` entry is also supported for a matching selector binding.

If a provider exposes a model alias without an immutable snapshot, retain its exact served name, observation date and `immutable_snapshot_verified: false` in the binding. The report carries these fields forward. The model-list endpoint and a successful chat request are checked separately because advertised services can be retired or inaccessible.

Provider timeouts and minimum gaps between calls can be frozen as `request_timeout_seconds` and `minimum_request_gap_seconds` in each binding. An exhausted infrastructure recovery marks the remaining units of that stage unavailable and proceeds to the next independent stage. Model replies still receive their declared scores and remain in the fixed denominator.

## GPU binding and execution

On the GPU host, re-export the same environment variables and bind the CPU plan to the actual host. `--selector-gpu` takes a physical index. The graph model uses BF16 and a 32K context. Binding validates the model bytes, original ECPA lineage, adapter, runtime packages, GPU identity, memory and driver.

```bash
"$RB_PY" -m scripts.run_task_execution bind \
  --plan "$RB_OUTPUT/plan.json" --bindings "$RB_OUTPUT/bindings.yaml" \
  --ecpa-root "$RB_ECPA" --selector-gpu 0 --output "$RB_OUTPUT/protocol.json"
```

Run the following in an AutoDL terminal with `tmux` or under a durable service with the same environment and worktree. Pass `--family local` for the two GPU jobs, or `--family hosted` for the hosted jobs on an approved CPU host with the same protocol and run records. Run one writer per run root. Each local probe holds a synthetic request loop for at least 60 seconds with thermal pacing. The `execute` command probes each loaded model and continues directly into its formal units. The runner preserves errors and proceeds to the next independent family.

```bash
"$RB_PY" -m scripts.run_task_execution execute \
  --protocol "$RB_OUTPUT/protocol.json" --output "$RB_OUTPUT/runs"
```

Read the run `status.json`, `errors/`, and `service-*/telemetry.jsonl` for progress, failures, temperature, clock throttling, and memory. The runner records each call reservation before inference and atomically publishes the unit result. Private request and response files retain the exact inference exchange under the ignored run root. Each family/method/menu stage and the receipt stage can reserve one new-identity infrastructure retry. Both attempts remain in the ledger. Existing sealed results are reused on restart. A crash can leave a reservation with no provider receipt, which is reported as unreconciled. Sampled GPU hours are reported separately from provider tokens. Actual host or provider charges require the relevant billing export.

## Submission artifacts

The analysis checks every current coordinate, original ECPA rollouts, and the archived source for the optional v13 figure. A missing coordinate prevents formal table generation.

```bash
"$RB_PY" -m scripts.analyze_task_execution \
  --protocol "$RB_OUTPUT/protocol.json" --runs "$RB_OUTPUT/runs" \
  --historical-root "$RB_HISTORICAL" --output "$RB_OUTPUT/report"
(
  cd "$RB_OUTPUT/report"
  sha256sum -c SHA256SUMS
)
```

Include the `booktabs`, `graphicx`, `longtable` and `pdflscape` packages when incorporating the LaTeX fragments. The large execution diagnostics table uses landscape appendix pages. Its V suffix denotes an executed violation. The report includes hashes of all current unit results and the historical component source. Keep the private run root with the frozen protocol and call ledger for reproduction.
