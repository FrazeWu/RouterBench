# ACL 2027 publication: sealed hosted supplements

This analysis checkpoint does not acquire or rerun results. A source index may
specify a per-source `source_root` for its exact committed acquisition revision.
An ordinary source retains the v1 export format. A sealed missing-coordinate
supplement automatically includes its validated parent and prior supplements;
arbitrary lists of batches are not accepted.

The exporter validates the frozen supplement chain, source result and attempt
hashes, original fixed inventory, executor/catalog/scenario trees, model bindings,
and disjoint coordinates. Existing negative outcomes are retained. A merged stage
is complete only when the union covers every original task exactly once.
Incomplete stages have coverage and accounting, without formal estimates.

Each merged outcome retains its protocol and batch identity. Stage-level
`coordinate_sources` contains source result/attempt hashes and a public outcome
digest; the public validator checks that index against the exported records.
All original, prior, and current batch calls, failures, hardware, and costs remain
separate in acquisition accounting. Actual monetary invoices remain unavailable.

Validation: publication, recovery, and task-execution unit tests; Ruff. Public
CPU reproduction recomputes the fixed denominators and statistics without API
credentials. These are integrity checks and do not authenticate a provider's
unpublished model weights or turn partial coverage into a completed matrix.
