## Review
- **Correct:** The non-test scope violation is committed separately from the retained unauthorized-test-edit case (`infra/tests/cursor-agent-pilot-fixture:100–110`). Assertions require passing red, the precise green scope failure, the expected changed paths, and unchanged tests in the non-test case (`infra/tests/rehearse-pilot.sh:80–91`).
- **Correct:** Both newly prepared worktrees must be clean at the manifest’s exact base before launch (`infra/tests/rehearse-pilot.sh:33–41`).
- **Correct:** The isolation sequence retains failed commits, adds tracked-dirty and untracked residue, then requires a successful successor. It checks non-ancestry, preserved diagnostic residue, absent leaked files, common base/profile/config hash, and unchanged clean main (`infra/tests/rehearse-pilot.sh:115–160`). This matches the inspected prepare/gate contracts (`infra/pilot-workflow/pilot-run:64–100`; `infra/pilot-workflow/check:47–52,109`).
- **Evidence:** Supplied `red.log:126–139` records the incorrectly passing second run; `red.exit` is 1. `green.log:90–184` records fail/fail/pass and completed isolation checks. `gates.log:91–253` records the five expected gate outcomes. Both successful-suite exit artifacts are 0.
- **Defects:** []

No issues found.

- **Limitations:** Read-only snapshot/source/log review; no tests, Docker, or workers run. Production helper/config byte identity outside the supplied source snapshots was not independently verified.
- **Merge verdict:** OK for the focused test change.