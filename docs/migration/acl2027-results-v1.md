# ACL 2027 methods: audit and publication

This analysis checkpoint changes no acquisition semantics. The running methods
batch remains bound to its original clean commit and sealed protocol. Results
from earlier model-family, ECPA, receipts and dynamic batches retain their own
protocols, metrics, hardware, denominators and failure identities.

After the methods queue ends, run from this committed, clean worktree:

```bash
PYTHONPATH=src:. python scripts/analyze_method_comparison.py \
  --protocol /path/to/acl2027-methods-v1/protocol.json \
  --work /path/to/acl2027-methods-v1/run \
  --output artifacts/private/acl2027-methods-audited-v1
```

The audit takes the acquisition process lock, verifies the sealed inventory and
source dependencies, compares the final heartbeat to disk, independently
recomputes all 240 tasks' safe and optimal routes, and replays every scored
episode through the original HTTP parser and trusted runtime using a mock HTTP
transport. It makes no network requests. Exact prompts, schemas, bindings,
stream aggregates, usage and runtime outcomes must match. Infrastructure
attempts, partial reservations and missing usage remain in the cost ledger.
Extra acquisition fields never pass the public outcome allowlist.

The output contains the sealed protocol, public per-episode outcomes, call
hashes/usage, failure index, coverage, six metrics and paired differences versus
Direct. A rate or paired difference is defined only for complete 240-task
components. Bootstrap intervals use 16 workflow templates, 10,000 replicates and
seed 29. They are descriptive intervals; the finite fixed inventory is the
evaluation population. Shared requested budgets do not imply matched compute.
Provider aliases are not verified immutable snapshots. Unknown charges and an
unavailable invoice are not zero cost.

For the main paper, `methods-main.tex` reports safe completion with explicit
STOP, exact optimum with STOP, executed violations and all-attempt call counts.
The full metrics, paired differences, accounting and coverage belong in the
appendix. Corresponding PNG and PDF figures show primary rates, paired effects,
terminal conditions, coverage and observed usage. Avoid duplicating the main
table as a main-paper chart. Public data, tables and figures share the same
`report.json` and hash manifest.

On a separate CPU machine, install the repository dependencies plus NumPy and
Matplotlib and reproduce from the public audited export:

```bash
PYTHONPATH=src:. python scripts/reproduce_method_comparison.py \
  --source /path/to/public-methods-export \
  --output /path/to/new-methods-products
```

This command first verifies all public hashes, then recomputes statistics and
requires exact equality with the audited report and byte-identical CSV/LaTeX.
It regenerates all PNG/PDF figures without credentials, network or GPU. This
public statistical reproduction does not claim to reproduce independent model
inference or expose private transcripts. Exact runtime replay uses the private
evidence retained at the acquisition site.

The methods supplement's completion cannot make the earlier, larger frozen
matrix complete. Missing family components and legacy failures remain explicit
in the final paper's coverage and source index.
