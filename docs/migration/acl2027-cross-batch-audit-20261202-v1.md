# ACL 2027 methods cross-batch audit, 2026-12-02

The original methods run and its missing-coordinate supplement have distinct
acquisition protocols, hardware and failure ledgers. They must not be relabelled
as a single acquisition. This analysis binds both frozen protocols and their
predetermined coordinate-source map, and preserves source protocol and batch on
every outcome, call and failure. It does not change any task, score, budget,
method, prompt or model binding. Negative scored outcomes are retained. Failed
donor calls at subsequently supplemented coordinates remain in the cost ledger.

`scripts/analyze_method_supplement.py audit` takes `--protocol` (the frozen
supplement), `--work` (its ended run), and a new `--output` directory. It locks
both source services, verifies their ended inventories, full donor ledger and
source hashes, independently audits all 240 task routes, and replays every
available scored result with zero network access. Unqueued supplement attempts
are rejected. Each of the four components needs all 240 fixed tasks for a formal
estimate; partial components have no rate or paired contrast. The original
single-batch analyzer keeps its strict identity checks.

The analysis exports source-bound JSONL data, a separately sealed analysis
identity, CSV and LaTeX tables, PNG and PDF figures, and all-attempt accounting
separately by acquisition batch. Missing usage and unavailable invoices remain
explicit. Hosted requests use zero local GPU hours; their latency is not a
measurement of the provider's GPU time. Workflow-template cluster intervals and
paired contrasts use the original statistical implementation and fixed seed.

`scripts/analyze_method_supplement.py reproduce --source EXPORT --output NEW`
verifies the public manifest and both source protocol seals, validates each
coordinate's original source and hash, and recomputes statistics and figures
without credentials, private transcripts, an API, or a GPU. CSV and LaTeX must
reproduce byte for byte. A public statistical reproduction does not replace the
private exact-request/runtime replay.

The union is an accounting and reproducibility repair, not a theory test or an
authorization to expand the diagnostic pilot. Gateway model aliases remain
service identities rather than verified immutable model snapshots. Shared caps
do not imply equal actual compute. Guarded zero executed violations do not
establish intrinsic safety. Contrary results remain evidence to interpret.
