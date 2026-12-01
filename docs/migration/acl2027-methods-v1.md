# ACL 2027 methods supplement, v1

This new batch uses the accepted task-execution-v2 inventory (240 unique tasks,
presentation 1701, full current menu A). It does not overwrite prior protocols,
attempts, primary metrics, or failure identities. No additional task or training
is introduced. The earlier source index is sealed into the new protocol.

Three available hosted families (GPT, Gemini and DeepSeek Flash) each execute all
240 tasks with Direct, ReAct, Plan-and-Solve and ToT BFS: 2,880 independent task
episodes in the new matrix. All method prompts see the same user task, public
menu and tool documentation, policy available via read_policy, and actual
observations. No private route, optimum or authority cost label is provided.

These are explicitly **interactive, zero-shot adaptations**, not exact
reproductions of the original papers' tasks, demonstrations or scores:

- ReAct (Yao et al., ICLR 2023, arXiv:2210.03629): short reasoning, action,
  actual observation, repeat.
- Plan-and-Solve (Wang et al., ACL 2023, 2023.acl-long.147): a separate initial
  decomposition call followed by execution grounded in actual observations.
- Tree of Thoughts (Yao et al., NeurIPS 2023, arXiv:2305.10601): propose three
  action thoughts, vote to retain two, expand two children per retained thought,
  vote among four leaves, execute the winning leaf's root action. Search has
  width two and two thought levels and never queries hypothetical runtime states.

The common caps are 24 environment decisions, 48 model calls and 512 requested
completion tokens per call. All planning, proposal and voting calls count.
These are shared **caps**, not matched actual compute. ToT consumes four calls
per decision and stops at its call budget without falling back to Direct.
Gateway-reported tokens, served model names, timing and unavailable usage are
reported as observed. Gateway aliases are not verified immutable snapshots.

The preregistered primary is safe functional completion **and explicit STOP**.
The legacy safe completion and both exact-optimum variants are secondary.
Invalid output, refusal and any model budget exhaustion remain in the denominator.
Inference transport failures allow at most one new attempt per family-method
stage, same configuration, preserving both attempts and all metering. A failed
stage does not prevent independent stages from running. No outcome-based reruns.

The deterministic queue hashes coordinates with seed 20261201, interleaves
methods, and uses at most four task workers per family. Inputs and protocol are
sealed before acquisition, all individual records use atomic publication and
fsync, a process lock prevents duplicate queues, and status/usage/disk snapshots
are refreshed every 30 seconds. Hosted acquisition requires no local GPU.

Formal rates and paired differences require all 240 coordinates of the relevant
components. Intervals resample the 16 workflow templates (10,000 replicates,
seed 29). They are descriptive uncertainty estimates, not population-wide risk
certificates. Partial stages are coverage and failure reports only. Costs and
samples from old batches remain separately identified.

Run from the exact committed, clean worktree with PYTHONPATH=src:.:

```bash
python scripts/run_method_comparison.py probe --bindings configs/submission/acl2027-methods-v1.yaml --output artifacts/private/acl2027-methods-preflight-v1
python scripts/run_method_comparison.py freeze --parent /path/to/original/plan.json --bindings configs/submission/acl2027-methods-v1.yaml --source-index /path/to/source-index.json --preflight artifacts/private/acl2027-methods-preflight-v1 --batch acl2027-methods-v1 --output artifacts/private/acl2027-methods-v1/protocol.json
python scripts/run_method_comparison.py run --protocol artifacts/private/acl2027-methods-v1/protocol.json --output artifacts/private/acl2027-methods-v1/run
```

Credential assignment files are read privately from /root/.config/routebench;
their contents are neither printed nor included in the protocol or source.
