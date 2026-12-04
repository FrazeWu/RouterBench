# Public release and agent handoff — 2026-12-04

This is the public source and research-material distribution on GitHub `main`.
It includes maintained code, catalogs, scenario fixtures, configurations, tests,
protocol documentation, manuscript sources, public outcome exports, accounting,
and historical PNG/PDF/CSV/LaTeX packages. It is not a completed E1–E7 evaluation.

## Start from a fresh clone

```bash
git clone https://github.com/FrazeWu/RouterBench.git
cd RouterBench
git rev-parse HEAD
uv sync --frozen --extra analysis --extra submission --group dev
uv run routebench --help
uv run pytest -q tests/unit/test_registered_case_identities.py tests/unit/test_submission_analysis.py
```

Python 3.12 is the reference runtime. Reading the public results, checking hashes,
and regenerating the archived tables require no GPU or API key. Local inference,
sandboxed execution, hosted acquisition, and LoRA experiments have separate
requirements; consult their frozen protocol before provisioning resources.

## Which results to use

- Current public snapshot: [`paper/open-results-20261204/README.md`](paper/open-results-20261204/README.md).
  Its Gemini Neon audit records 960/960 task-method outcomes. That completes this
  acquisition batch, not every planned experiment. Gateway aliases are not verified
  immutable model snapshots.
- Material inventory: [`paper/README.md`](paper/README.md). Dated packages are
  historical analysis/rendering snapshots, often of the same observations. Never
  pool them as independent trials or count images as extra experiments.
- Original migration: [`HANDOFF-20261127.md`](docs/migration/HANDOFF-20261127.md),
  [`restart instructions`](docs/migration/restart-autodl-20261127.txt), and
  [`r1 submission`](docs/migration/submission-20261128-r1.md).
- Later protocol history: [`docs/migration`](docs/migration). Read the batch-specific
  manifest, evaluator and scoring definitions before combining results.

The planned 2,400-cell dynamic next-hop matrix, original local BF16/32K matrix,
and LoRA receipt ablation remain incomplete. Some frozen hosted bindings were
unavailable. Missing invoices are unknown costs, not zero. Historical diagnostics,
simulated receipt controls, and alternate model bindings cannot fill those gaps.
Hardware, cost and statistical units must stay separate across batches.

## Verify and reproduce

Verify the current public export:

```bash
(cd paper/open-results-20261204 && sha256sum -c SHA256SUMS)
```

Historical packages have their own manifests. Run each check inside its package,
without editing CSV line endings or other bytes covered by the manifest. For a
CPU-only reproduction of the historical readable-v3 package, use a separate Python
3.12 virtual environment (the script installs its pinned dependencies):

```bash
python3.12 -m venv /tmp/routebench-paper-env
. /tmp/routebench-paper-env/bin/activate
bash paper/results-20261203-acl-readable-v3/reproducibility/regenerate.sh /tmp/routebench-paper-reproduced
```

Use a new output directory. This recomputes published-data arithmetic and plots
from that archived package, not the later Neon acquisition. Check its README for
statistical definitions and limitations. Public hashes and outcome exports do not
reconstruct private prompts/responses; exact private replay is not promised by this
public distribution. No acquisition or paid requests are needed for this command.

## Continue with another agent

Read [`AGENTS.md`](AGENTS.md) before changing benchmark code or scenarios. Preserve
published protocols and failed attempt identities. Make changes in an isolated
checkout, run relevant tests, commit a clean checkpoint, then freeze a new protocol
identity before any formal evaluation. Do not start a paid queue merely because a
queue definition exists. Verify resource availability and provider bindings first.
Record source SHA, model identity, protocol hash, batch identity, seeds, hardware,
all attempts and missing coordinates. Negative outcomes remain in the denominator.

Runtime `artifacts/`, account credentials, private acquisition prompts/responses,
model weights, Python environments and host SSH keys are excluded. They are not
required to inspect the public data. Local model reproduction requires acquiring
the protocol's exact snapshots under their upstream terms. Configure any provider
credentials through the documented environment variables; never commit them.

## Licensing and third-party material

Original source and self-authored scenarios use GPL-3.0-only; see [`LICENSE`](LICENSE).
Dependencies, imported datasets, model weights and ACL style retain upstream terms;
see [`data/external/README.md`](data/external/README.md). Manuscript prose is outside
that software/data license statement. The bundled Noto font retains its
[SIL Open Font License](paper/results-20261202-ppt-v1/assets/OFL.txt). Historical
source archives retain the notices of their original checkpoints. This repository
makes its research records inspectable without asserting rights over third-party
services or model weights.
