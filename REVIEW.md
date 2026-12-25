# Review policy

@CODING_STANDARDS.md

Prioritize findings that weaken deterministic gates or role isolation, misroute work into a worker queue, put persistent volumes or credentials at risk, or change model spending. Call out new model calls, retries or fallbacks, provider or model changes, and concurrency increases. Cite the affected path and the observable failure or missing check.

Factory volumes are disposable greenfield data: flag a destructive volume operation that skips the snapshot in `docs/OPERATOR_POLICY.md`, but don't ask for extra staging, custody or approval ceremony. Every P0 to P2 finding that holds up gets fixed before merge. A P3 is fixed if it takes a few lines, otherwise logged in the PR. A declined finding needs a stated reason. Severity sets the order of fixes and whether a recheck is needed (P0 and P1 only).

Distinguish offline tests from live installation and verification. Do not treat experimental code or archived evidence as installed behavior. See `AGENTS.md` for approval boundaries and `.coderabbit.yaml` for reviewer scope.

Sources: PRs #1–2 and existing operator and CodeRabbit guidance. The reviewed history does not establish a severity ladder or recurring exceptions.
