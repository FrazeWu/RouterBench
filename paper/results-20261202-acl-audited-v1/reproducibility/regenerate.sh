#!/usr/bin/env bash
set -euo pipefail
export MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-2}"
bundle_dir="$(cd "$(dirname "$0")/.." && pwd)"
output_dir="${1:?provide a new output directory}"
source_dir="$(mktemp -d)"
trap 'rm -rf "$source_dir"' EXIT
tar -xzf "$bundle_dir/reproducibility/source-code.tar.gz" -C "$source_dir"
python -m pip install -r "$bundle_dir/reproducibility/requirements.txt"
PYTHONPATH="$source_dir/src:$source_dir" python -m scripts.render_acl_submission   --reproduce "$bundle_dir" --output "$output_dir"
