# ACL 2027 hosted recovery v2

The user reauthorized the existing interfaces with no spending cap. This batch
preserves the original fixed 240 tasks, bindings, transport, executor, scoring,
valid negative outcomes and all historical failures. It does not restart an
exhausted stage. A separately numbered protocol acquires only still missing
coordinates after the original batch and its first supplement are combined.

`scripts.task_execution_recovery --prior-index FILE` accepts a JSON list of
`protocol_path`, `source_root`, and `runs` descriptors for first-generation
supplements. Their protocol seals, clean source revisions, identical executor /
catalog / scenario Git trees, original parent identity, task inventory, binding,
result hashes and attempt identity hashes are verified before freezing and again
before execution. Duplicate donors, overlapping outcomes, source changes, new
donor results and reruns of any valid outcome invalidate the frozen queue.
The old single-parent protocol kind and validation remain available unchanged.

For the current sources, Mistral has 147 original plus one supplemental valid
outcome, leaving 92; GLM has eight original plus four supplemental valid outcomes,
leaving 228. These counts are verified from sealed files, never selected by score.
The new stage retains the existing one infrastructure recovery allowance and
distinct attempt identities. Previous attempts, probes, usage and unknown costs
must remain in the publication accounting. Publication must merge disjoint rows
with their original protocol and hardware identities before calculating any
240-task rate. A partial component has no formal rate. No hosted immutable
snapshot or actual monetary invoice is asserted by this recovery.
