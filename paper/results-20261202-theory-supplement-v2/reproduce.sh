#!/usr/bin/env bash
set -euo pipefail
package_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
python_bin="${PYTHON_BIN:-python3}"
output_dir="${1:-${package_dir}/cpu-reproduction}"
source_dir="${package_dir}/source"
if [[ ! -d "$source_dir" ]]; then
    tar -xzf "${package_dir}/source.tar.gz" -C "$package_dir"
fi
cd "$source_dir"
export PYTHONPATH="$source_dir/src:$source_dir"
export MPLBACKEND=Agg
export OMP_NUM_THREADS=1
export OPENBLAS_NUM_THREADS=1
exec "$python_bin" scripts/reproduce_theory_supplement.py --data "${package_dir}/data" --output "$output_dir"
