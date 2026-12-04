# RouteBench publication materials

This directory contains the manuscript source, current public result snapshot, figures,
tables, and archived analysis packages. Start with [`open-results-20261204`](open-results-20261204/README.md)
for the current audited display package. Its README records the result scope, known
limitations, statistical unit, model identity caveats, cost reporting, and which study
matrices remain incomplete. The presence of a plot or an archived result bundle does not
mean that every requested experiment was completed.

## Archived packages

The dated `results-*` directories and matching ZIP files preserve earlier analysis and
presentation snapshots, including their manifests and source archives. They are retained
for provenance and comparison; do not combine their rows with the current package or
interpret successive renderings as new independent experiments. In particular:

- `results-20261203-acl-readable-v3/` is the latest full historical table/figure bundle
  from the prior analysis series.
- `results-20261202-acl-audited-v1/` and `results-20261202-cross-batch-v4/` contain
  earlier audited and cross-batch analyses.
- `results-20261202-acl-preview-*`, `results-20261202-ppt-v1/`, and
  `RouteBench-latest-PPT-20261202.zip` are review/presentation snapshots, not the current
  canonical result package.
- `results-20261201/` and `results-20261202-theory-supplement-v2/` preserve earlier
  results, diagnostics, and theory supplements.
- `RouteBench-PNG-20261202.zip` contains an image-only presentation export. The adjacent
  verification JSON files record the original delivery checks.

Each package with a `SHA256SUMS` file can be checked from its own directory with:

```bash
sha256sum -c SHA256SUMS
```

The source-code archives inside result packages are historical snapshots. The repository
root is the maintained source tree. Read [`AGENTS.md`](../AGENTS.md) before asking an
agent to author scenarios or change formal protocols. Install the development and
analysis dependencies and run the test suite with:

```bash
uv sync --extra analysis --group dev
uv run pytest
```

For manuscript rendering, use `main.tex` and the checked-in ACL style and bibliography
files. The PDFs and PNGs in the result packages are pre-rendered review artifacts; their
exact data sources and interpretation are documented beside each package.
