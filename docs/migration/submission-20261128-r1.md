# Submission batch `submission-20261128-r1`

The batch uses the 2026-11-27 handoff branch and verified Release attachments.
Restore the original ECPA workspace at `/home/dasp/projects/RouteBench`. Use
`bindfs --no-allow-other` to mount the expanded workspace or mount a verified
read-only SquashFS image of the same restoration. Restore Git histories with
`restore_repositories.py` before creating the image. Keep the fixed snapshots
at their recorded model paths. Verify weights and original configuration against
`model-manifest.json`. The native E3 validation checks the original collection,
fit, tune, calibration, test, and the single 64-update seed-29 adapter.

`configs/submission/host-3090x2-20261128.yaml` gives Qwen3-14B both GPUs through
tensor parallelism. The other graph models use GPU 1. Graph runs use port 18011,
BF16 and the original 32,768-token context. Supplement runs use port 18012, the
parent context and a 0.75 vLLM per-device memory fraction to leave GPU 0 space
for the seed-29 selector. The host retains the default power and compute mode.
Original request gaps and thermal limits stay in the experiment configuration.

From the clean committed source, use the verified runtime and permanent paths
for the batch directory, model manifest, and original ECPA parent.

```bash
export PYTHONPATH=src
binding=configs/submission/host-3090x2-20261128.yaml
parent=/home/dasp/projects/RouteBench/artifacts/private/ecpa-final-230a11174cef

"$runtime" -m scripts.probe_submission_models \
  --host-binding "$binding" --ecpa-root "$parent" --output "$batch/engineering"
"$runtime" -m scripts.freeze_submission \
  --host-binding "$binding" --ecpa-root "$parent" --model-manifest "$model_manifest" \
  --engineering-probes "$batch/engineering" --output "$batch/frozen-protocol.json"
bash scripts/run_submission_batch.sh "$runtime" "$batch/frozen-protocol.json" "$batch"
```

The engineering probe uses a synthetic JSON request and a synthetic selector
context at its original bound. It checks the real seed-29 adapter concurrently
with the supplemental task server. Formal acquisition starts after the freeze.
The queue runs E9, E1, E2, next-hop, E4, E5, E6 and E7 in sequence. Resume the
same command after restoring the original mount following a reboot. The queue
checks sealed results and retains one predeclared infrastructure recovery per
job. It uses A only from the matching Qwen3-14B E1 records in the new batch.

The delivery directory contains the sealed protocol, source bundle, pinned
runtime requirements, E7 report and reproduction index, result and cost tables,
graph figure, and compressed raw batch. Verify it with `sha256sum --strict -c
SHA256SUMS`. GPU device hours are occupancy estimates. This shared local host
has no supplied rental invoice. The recovered E3 receipt carries the original
conservative charges and missing-telemetry limitations.
