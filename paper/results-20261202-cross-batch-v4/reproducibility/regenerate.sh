#!/bin/bash
set -euo pipefail
archive_dir="$(cd "$(dirname "$0")" && pwd)"
input_dir="$(dirname "$archive_dir")"
target_dir="${1:?usage: bash regenerate.sh /absolute/new-output-directory}"
cd "$input_dir"
sha256sum --quiet -c SHA256SUMS
work_dir="$(mktemp -d)"
trap 'rm -rf "$work_dir"' EXIT
tar -xzf "$archive_dir/source-code.tar.gz" -C "$work_dir"
# Set PAPER_PYTHON to a Python 3.12 environment with requirements.txt installed.
cd "$work_dir"
PYTHONPATH=src:. "${PAPER_PYTHON:-python}" -m scripts.render_paper_results \
  --base "$input_dir/data/base" --llama "$input_dir/data/llama" \
  --gemma "$input_dir/data/gemma" --flash "$input_dir/data/flash" --output "$target_dir" \
  --methods original="$input_dir/data/methods/original" \
  --methods gpt-union="$input_dir/data/methods/gpt-union" \
  --methods claude="$input_dir/data/methods/claude" \
  --methods-families original=deepseek_flash,gemini \
  --methods-families gpt-union=gpt \
  --methods-families claude=claude \
  --source-archive "$archive_dir/source-code.tar.gz" \
  --analysis-revision "$(cat "$input_dir/data/analysis-revision.txt")"
