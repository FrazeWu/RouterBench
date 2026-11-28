#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 3 ]]; then
    echo 'Usage: bash scripts/run_submission_batch.sh PYTHON FROZEN_PROTOCOL BATCH_DIRECTORY' >&2
    exit 2
fi
# Preserve the interpreter entry point in its virtual environment.
runtime="$(realpath "$(dirname "$1")")/$(basename "$1")"
manifest=$(realpath "$2")
batch=$(realpath "$3")
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export PYTHONPATH=src

"$runtime" -m scripts.run_submission_queue --manifest "$manifest" --output "$batch/runs"
if [[ -d "$batch/delivery" ]]; then
    cd "$batch/delivery"
    sha256sum --strict -c SHA256SUMS
else
    "$runtime" -m scripts.package_submission \
        --manifest "$manifest" --runs "$batch/runs" --output "$batch/delivery"
fi
