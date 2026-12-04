# PPT results package: 2026-12-02 v1

This checkpoint renders existing results. It does not run models, change frozen
metrics, pool independent pilots into full matrices, or complete missing experiments.

## Inputs and scope

The portable input bundle is `paper/results-20261202-ppt-v1/` in the delivery
workspace. Its `data/source-files.json` identifies 143 copied source files by
original path, portable relative path, and SHA256. The renderer verifies every
source digest before producing pages. The package includes:

- Cross-batch v4 results: nine complete model-family components, complete
  Flash/GPT method matrices, independent ECPA, dynamic and historical results,
  diagnostics, and acquisition accounting.
- Theory supplement v2: receipts observations and simulator controls, failure
  categories, STOP sensitivity, and depth/structure diagnostics.
- Latest Gemini-4-neon and Claude pilots: independently audited 24 fixed tasks
  per method, four methods each. Their protocol IDs are recorded in `manifest.json`.

Each page exports a CSV and source references in the manifest. Reused source
results preserve their original scoring definitions, sample units, confidence
intervals, and batch identities. Family metrics do not add a STOP requirement;
the full four-method comparison explicitly requires STOP. Exploratory scoring
and simulator controls remain labelled as such.

The current dynamic result covers A-D only. Frozen DeepSeek-V3/Kimi and other
original-matrix gaps remain missing. This presentation is not a claim that the
original fixed matrix or full E7 is complete. Gateway model aliases are displayed
as recorded, without claiming independently verified immutable weights. Available
usage records do not establish actual rental bills.

## Presentation design

The renderer creates 37 pages: 18 figures and 19 PNG tables, with 16 main pages.
Every page has a fixed 16:9 canvas, 3840 x 2160 PNG, vector PDF, large type,
consistent model/method order, source notes, and explicit denominators. Dense
accounting is paginated. Colour is consistent across related panels and does
not replace numeric labels. The main and complete PPTX decks embed slide-sized
PNGs; their plots and tables are not native editable PowerPoint objects.

The HTML gallery filters main/all pages and links PNG, PDF, and CSV exports.
It must be served through a scoped static HTTP service when previewed.
The bundled Noto Sans CJK SC font includes its OFL licence.

## Reproduce

```bash
python -m pip install -r docs/ppt-results-requirements.txt
python scripts/render_ppt_results.py \
  --input /path/to/results-20261202-ppt-v1 \
  --output /path/to/redrawn-ppt
```

On constrained hosts, render one section per process and then assemble the decks:

```bash
for section in families full_methods pilots ecpa_dynamic receipts diagnostics strata appendix_tables coverage_accounting; do
  python scripts/render_ppt_results.py --input /path/to/results-20261202-ppt-v1 --output /path/to/redrawn-ppt --section "$section" || exit 1
done
python scripts/render_ppt_results.py --input /path/to/results-20261202-ppt-v1 --output /path/to/redrawn-ppt --assemble-only
```

For stricter memory limits, replace the section loop with a loop over pages:

```bash
for page in $(seq 1 37); do
  python scripts/render_ppt_results.py --input /path/to/results-20261202-ppt-v1 --output /path/to/redrawn-ppt --page "$page" || exit 1
done
```

Page records preserve fixed page numbers. Assembly requires all 37 page records.
Combined PDFs are assembled from finished single-page PDFs;
rendering does not retain a growing combined PDF or PowerPoint deck in memory.

The input bundle supplies `assets/` and `data/`; no API keys, GPU, private prompts,
or original host paths are required. The bundle's `reproducibility/` directory
also contains a portable script copy and `requirements.txt`. Its
`renderer-checkpoint.txt` records the committed renderer revision. The renderer
records its Git HEAD in the output manifest when run from this checkout.

## Validation

Before delivery, run Ruff and compile the renderer; check every source digest,
page source reference, exported PNG dimension, single-page PDF, nonempty CSV,
combined PDF page count, and both PPTX slide counts. Compare key exported
metrics with the audited source results and visually inspect contact sheets
and representative full-size figures/tables. Scan the delivery for credentials
without printing matched values. Generate `SHA256SUMS`, test ZIP integrity,
and verify the HTTP-downloaded archive digest against the local archive.

`validation.json` in the delivered package records these checks. No fresh model
results are generated or selected by this rendering workflow.
