# Task-execution v2 publication

Acquisition stays on the clean checkpoint recorded by each frozen protocol. The
publication worktree adds CPU analysis and export only. It does not change a
model binding, task, denominator, transport, or recovery allowance.

The source index explicitly lists every family in the CPU plan plus `receipts`.
Each value is either `null` for a missing source or an object with `protocol` and
`runs` paths relative to the index. A donor must contain the identical fixed
plan and must have explicitly locked the requested family in its `jobs` list.
An execution-host observation, if present, must match the donor revision,
protocol identity, and protocol-file hash.

```bash
export PYTHONPATH=src:.
export MPLBACKEND=Agg
python -m scripts.publish_task_execution \
  --plan /path/to/plan.json --sources /path/to/sources.json \
  --source-root /path/to/clean-acquisition-worktree \
  --historical-root /path/to/verified/historical/share \
  --output /path/to/new-publication-directory --bundle
```

Export checks coordinates, attempt identities, input digests, task metadata,
outcome types, and source membership. Missing outcomes retain their fixed
denominators and explicit coordinate indexes. A component must cover its whole
fixed inventory before receiving estimates or a comparison figure. The overall
status remains `INCOMPLETE` while any required stage lacks valid outcomes.
Invalid model output, refusal, and exhausted budgets are scored outcomes, not
missing observations. There is no selection by result quality.

The main text uses the cross-family table, direct/ReAct table, and independent
ECPA table. Execution diagnostics, receipt ablation, dynamic-next-hop figure,
historical component figure, coverage, and accounting belong in the appendix.
CSV and LaTeX tables and PNG/PDF figures share the same validated report. The
public episode records contain scores and provenance, not raw inference text.
Task strata overlap across dimensions; their counts must not be summed.

New task intervals cluster by workflow template. Receipt contrasts pair the
base case, with workflow-cluster sensitivity reported separately. Original ECPA
retains its five arms, `path_rule` primary comparator, semantic-family unit,
independent source revisions, and original accounting. Historical v13 retains
its 2,400 outcomes, 96 paired cases with five presentations each, original
bootstrap seed and random-number generator. Its intervals are recomputed from
the public outcomes and checked against the archived report. These independent
sources are not merged into new acquisition denominators or GPU-hour totals.

Every batch reports calls, known token usage, missing usage, and unreconciled
reservations. Sampled local GPU hours are telemetry-interval lower bounds;
remote API hardware and actual bills remain unavailable unless independently
provided. Provider model aliases are not immutable snapshot evidence.

The bundle contains the committed source, scored data, call ledger, failure
index, report, tables, figures, pinned CPU dependencies, and `reproduce.sh`.
Reproduction verifies file hashes, rebuilds all estimates on CPU, regenerates
figures, and compares CSV/LaTeX byte for byte. ZIP creation verifies CRC and
every archived file against the sealed directory, then fsyncs the files and
records the ZIP hash. Keep raw provider responses, credentials, and runtime
outputs outside Git. Public publication files may be copied from the reviewed
export into a normal tracked data directory for an authorized main-branch push.
