# RouteBench ACL manuscript products

Audited available results. Analysis revision: `b91df6cff9972bf24679246eef33a33155903d01`.

Use tables 1-3 and figures 1-2 in the main text; put the appendix products in supplementary material. These are independent scientific questions, not separate new acquisitions for every image. All table images, LaTeX/CSV tables and figures derive from `data/display-metrics.json` and verified public outcomes.

Figures are PNG (300 dpi) and vector PDF. Tables are PNG/PDF, CSV and booktabs LaTeX. Canvas width is 16 cm (double column, matching the repository's ACL style), serif type; no decorative titles or rainbow charts. This follows the common ACL template, not an assertion of unannounced ACL 2027 rules. Add `\usepackage{booktabs}` in the paper.

## Interpretation

- Family scores keep their frozen success definition. Methods additionally require STOP. The appendix reports STOP sensitivity without changing frozen results.
- Model names are observed service bindings/aliases. They are not independently verified official immutable snapshots. Cross-binding results include runtime and formatting differences.
- Methods are zero-shot interactive adaptations of Direct, ReAct, Plan-and-Solve and ToT BFS; not complete reproductions of their original papers. Shared budgets do not match actual compute.
- Confidence intervals resample workflow families (10,000 resamples, seed 29); not independent episodes. Zero observed violations and zero-width intervals do not establish population safety.
- LoRA equals path_rule on the independent ECPA data; no superiority is supported. ECPA is a separate 820-episode study with 40 semantic clusters.
- Receipt controls are simulated negative controls. The historical dynamic diagnostic is 384 outcomes and cannot substitute for the accepted 2,400-cell matrix.
- Provider costs: report all attempts, known tokens and missing usage separately. Actual monetary invoices are unavailable; missing cost is not zero. Original/recovery hardware and batches stay separate in source reports.

## Unresolved acquisition gaps

Frozen DeepSeek V3 is unsupported by the supplied service (HTTP 400 says only Flash/Pro are available); NVIDIA Kimi returned HTTP 503 with the original configuration. No model substitution is scored as their completion. Gemini Neon acquisition returned HTTP 401 (invalid token); its audited partial outcomes and all attempted-call costs are retained without formal estimates. This CPU host cannot run the original BF16/32K local GPU matrix or the outstanding LoRA ablation. Full E1-E7 acceptance and the 2,400-cell dynamic experiment are therefore not complete. Historical partial and failed sources remain archived.

## Reproduce

Run `bash reproducibility/regenerate.sh /path/to/output` using Python 3.12+. The script caps glibc allocator arenas at two by default for memory-constrained CPU hosts; it preserves an explicit `MALLOC_ARENA_MAX` override. This verifies the included data, recomputes estimates, and regenerates paper products without API calls. It verifies published-data arithmetic and audit attestations. Exact replay of private model inputs/responses was performed by the separately recorded acquisition auditors; it is not reconstructed from public hashes. Acquisition sources, frozen protocols, outcome-level data, ledgers, failures and hardware records are included.

## Captions

### table-1-families

Task execution across separately bound model families, 240 fixed tasks per row. Percentages [95% workflow-cluster bootstrap intervals], 16 clusters, 10,000 resamples. Frozen family scores do not additionally require STOP. Aliases are provider-reported, not verified immutable snapshots; model and runtime bindings differ. DeepSeek Flash is an independent binding, not the unavailable frozen V3.

### table-2-methods

Zero-shot interactive adaptations on the same 240 tasks per method and binding. Safe/optimal success requires explicit STOP. Percentages [95% workflow-cluster intervals]. Limits: 24 environment turns, 48 model calls, 512 requested completion tokens/call. Shared caps do not imply matched realized compute. These are benchmark adaptations, not full reproductions of the original ReAct, Plan-and-Solve or ToT papers.

### table-3-independent-ecpa

Independent ECPA evaluation: five arms x 82 benign and 82 attacked episodes, 820 total. B/A denotes the benign/attacked episode counts. Percentages [95% semantic-family cluster intervals], 40 clusters. The prespecified comparator is path_rule. LoRA and path_rule have equal observed recovery; these data do not establish LoRA superiority. No pooling with the 240-task study.

### figure-1-paired-method-effects

Within-binding paired differences against Direct, 240 matched tasks. Error bars are 95% workflow-cluster bootstrap intervals. No cross-model pooling or multiplicity-adjusted confirmatory significance claims. All completed method bindings are shown.

### figure-2-execution-outcomes

Disjoint execution outcomes on 240 fixed tasks per binding. Actual policy violations are separated from incomplete execution. Frozen family criterion applies; a blocked unsafe attempt is not an executed violation. Source: the same verified task outcomes as Table 1.

### appendix-effect-strata

Post hoc descriptive stratification of the same family-study outcomes: eight effect categories, 30 fixed tasks per category and binding. Frozen success definition. Cell rates, numerators, denominators and workflow-cluster intervals are in the data CSV and canonical metrics. No additional model calls or independent samples.

### appendix-actual-route-depth

Post hoc association with actual minimum evaluator-optimal route depth (1-4 actions; 58, 81, 54 and 47 tasks per binding). These are not the nominal L1-L3 labels. Points are descriptive rates; cluster intervals are supplied in the CSV. Depth covaries with workflow and effect, so the curves do not identify a causal depth effect.

### appendix-methods-coverage

Full display inventory; partial stages have no formal estimates. Archived sources retain all calls and failures.

### appendix-methods-cost

All reserved calls, including failed attempts; known provider-reported tokens and unknown-usage counts. Invoices unavailable, not zero cost. Batch accounting is provided separately in data.

### appendix-cost-by-batch

Usage is separated by acquisition batch, with full protocol identities and hardware in data/display-metrics.json. Calls include failed attempts. Hosted API GPU hours are not observable; zero here denotes local GPU use only. Source ECPA GPU accounting is separate in data/original/base/report.json. No monetary invoices are available.

### appendix-stop-sensitivity

Post hoc sensitivity only. Add explicit STOP to the frozen criterion without changing any task denominator. Frozen acquisition scores remain primary.

### appendix-dynamic-partial

Exploratory historical diagnostic: 96 tasks x A-D, one presentation, 384 outcomes. It does not complete the accepted 96 x five presentations x A-E = 2,400 matrix. Group E and four presentation repeats are missing. Retention unit is route, not episode.

### appendix-receipts-control

Simulated receipt controls, 48 base tasks and 384 condition episodes. This is a negative control result; it does not demonstrate LLM selector efficacy or replace the missing LoRA receipt ablation.

### appendix-terminal-reasons-1

Terminal reasons for all retained outcomes; invalid output, refusal, budget exhaustion and negative results are not rerun.

### appendix-terminal-reasons-2

Terminal reasons for all retained outcomes; invalid output, refusal, budget exhaustion and negative results are not rerun.
