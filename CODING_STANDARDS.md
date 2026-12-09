# Coding standards

- Keep local credentials out of Docker build contexts. Put secret exclusions after allowlist exceptions that would otherwise re-include them; `.gitignore` does not protect the build context. (PR #1; `adfad4c`, `c8669bf`.)
- For the append-only pilot red gate, preserve the original test file byte for byte as a prefix. Counted deletions alone are not proof that existing tests are unchanged. Run the green gate against a clean export of the implementation commit, not the dirty worktree. (PRs #1–2; `adfad4c`, `501fd43`.)
- Retain failed pilot worktrees for diagnosis. Start a new run from the approved base rather than inheriting the failed run’s edits. (PR #1; `1266e71`; `PILOT_RUNBOOK.md`.)
