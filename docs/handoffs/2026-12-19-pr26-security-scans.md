# Handoff: finish PR #26 (security scans) and land PRs #25–#27

Written December 19, 2026, when the session that built this stopped because its context had grown expensive. The companion handoff, [`2026-12-19-host-lessons-for-gas-city.md`](2026-12-19-host-lessons-for-gas-city.md), covers the separate follow-up: host-side ideas to fold into the Gas City factory design.

## Goal for the next session

1. Triage the four open Grok findings on PR #26 (below), fix what holds up, and record any declines in the PR.
2. Add the PR #26 review-log rows.
3. Leave PRs #25, #26 and #27 ready for the owner to merge, then report once.

Don't run another `review-pr` round on PR #26 unless a fix changes the design. It has had five rounds (table below), well past the one-recheck rule in `AGENTS.md`. Verify fixes with the self-test, the clean scan and CI.

## Open PRs

| PR | Branch | Head | What it is | Who merges |
| --- | --- | --- | --- | --- |
| #25 | `docs/session-merges` | `dea60b5` | Sessions may merge their own reviewed PRs; owner-merge list (gates, security, agent rules, scan exceptions, Compose policy and snapshot) | Owner: changes `AGENTS.md` |
| #26 | `ci/security-scans` | `37bd529` | Seven required CI scans plus CodeQL and Dependabot | Owner: security gate |
| #27 | `docs/host-lessons-handoff` | this branch | The two handoffs | Owner, or a session after #25 merges (docs only) |

Merge #26 first. The `main` ruleset requires its checks, so #25 and #27 stay blocked until the workflow exists on `main`, and each then needs updating onto `main`.

## What PR #26 adds

- `.github/workflows/security.yml`: jobs `scan (shellcheck|gitleaks|trivy|semgrep|zizmor|compose|selftest)`, actions pinned by SHA, read-only permissions, weekly schedule.
- `infra/tests/security-scan.sh <scanner|all>`: one script runs each scanner in a pinned image, locally and in CI. Each scanner has a coverage floor, so an empty scan fails.
- `infra/tests/scanners.Dockerfile`: pinned scanner images, so Dependabot can update them.
- `infra/tests/scan-report.py`: summarizes Trivy and Semgrep JSON and enforces floors.
- `infra/tests/compose-policy.py` + `infra/tests/compose-rendered.json`: renders every tracked Compose stack offline with `--profile '*'` and every variable set to `policy-sentinel`. It then checks a key allowlist (no ports, privileged, host network, extra caps, binds, etc.) and compares the result with the committed snapshot. Any change to effective config fails until someone runs `COMPOSE_SNAPSHOT_UPDATE=1 bash infra/tests/security-scan.sh compose` and reviews the diff. PR #25 makes changing the snapshot an owner-merge change.
- `infra/tests/security-scan-selftest.sh`: clones the repo, plants one known problem per scanner, and requires each to fail, reading only that scanner's section of the log.
- `.gitleaks.toml`, `.trivyignore.yaml`, `.semgrepignore`: narrow, commented exceptions (Gas City `session_key` values in evidence; non-root images that Trivy misreads).
- ShellCheck fixes across existing scripts. Four hash-pinned factory scripts are linted with per-file exclusions instead of being edited.

Local verification at `37bd529`: `bash infra/tests/security-scan.sh all` exits 0 (39 files + 4 pinned, 139 commits, 7 Trivy targets, 133 Semgrep files, zizmor clean, 9 stacks), and the self-test exits 0. CI passed on `ab6b145`. Check that it also passes on `37bd529`.

## Open findings (Grok, run `gasCity-pr26-20261219T085419`)

My first read on each; verify against the code before acting.

1. **P1: the render hides live project name and default image.** `-p policy` overrides `name:` and the sentinel replaces `${GASCITY_FACTORY_IMAGE:-sha256:…}`, so changing either stays green. Likely valid and cheap: add a second render per stack with no `-p` and no sentinels, and snapshot those too.
2. **P1: the self-test doesn't prove the coverage floors fail.** Deleting the floors (file count, commits scanned, `MIN_TRIVY_TARGETS`, `MIN_SEMGREP_FILES`, the `infra/tests` check) still passes it. Valid: feed `scan-report.py` undersized reports and force the floors, then assert failure.
3. **P1: the Option C scan uses a stub instead of the real generated overlay.** This was declined twice already. `rehearse-option-c.sh` asserts the exact mount set, but that rehearsal isn't in CI, which is Grok's counterpoint. Either render the real overlay shape (two read-only fixture binds, allowlisted by target) or decline again in the PR with the reason.
4. **P1: the self-test skips the hash-pinned ShellCheck path.** Valid: plant a new warning in one pinned file that its exclusions don't cover, and assert the log names it and still reports `4 hash-pinned`.

Opus's P1 from the same run (services behind profiles weren't rendered) is fixed in `37bd529`. CodeRabbit found nothing.

## Review history for the log

Add one row per run to `docs/evidence/host-review-log.md` (table at line ~155 on `main`), on PR #26's branch. Output directories are under `~/.local/state/pi-reviews/`; findings counts are frontier / CodeRabbit / Grok.

| Run | Depth | Findings | Notes |
| --- | --- | --- | --- |
| `gasCity-pr26-20261219T002158` | auto | failed / — / 3 | Frontier failed; CodeRabbit not in that run |
| `gasCity-pr26-20261219T012542` | full | 8 / 3 / 3 | First full review; Compose deny-list gaps |
| `gasCity-pr26-20261219T015806` | — | — | Exited on head mismatch (started before GitHub saw the push) |
| `gasCity-pr26-20261219T022801` | auto | 4 (focused) / 2 / 1 | After the allowlist redesign |
| `gasCity-pr26-20261219T024521` | auto | failed / 0 / 5 | Frontier hit the Claude 5-hour limit; led to the snapshot redesign |
| `gasCity-pr26-20261219T085419` | auto | 1 (lite) / 0 / 4 | Profiles fix done; Grok's 4 open |

Author: Opus session (`pi-claude-cli/claude-opus-5-5`). Opus also reviewed it as frontier reviewer, so the author-conflict rule was not followed on this PR. Note that in the log, along with the fact that Grok found most of the Compose gaps.

Also record in the log or PR: the Compose check took four rounds because each fix patched a deny list. Switching to an allowlist plus a rendered snapshot was the rethink the rules call for.

## Things to know

- **Repo settings already done:** the owner turned on secret scanning, push protection, Dependabot alerts and security updates, CodeQL default setup and private vulnerability reporting. Ruleset `29976252` on `main` blocks deletion and force-push and requires the seven `scan (…)` checks with strict up-to-date branches. There's no classic branch protection.
- **CodeRabbit PR app:** the repo has fewer than 10 stars, so it reviews only when someone comments `@coderabbitai review` (PR #25 adds this to the rules). The CLI run inside `review-pr` is separate.
- **Docker Desktop stopped once mid-session.** The scan failed closed, as it should. Start it with `open -a Docker`.
- **TruffleHog can't read this repo's SHA-256 Git objects.** Gitleaks can, and that's what CI uses.
- **Worktrees:** `../gasCity-sec` is PR #26 and `../gasCity-handoff` is PR #27; remove both after merge. The main checkout is on `test/catalog-native-c3` from another session; leave it alone. Scratch logs in `/tmp/secbase` can be deleted.
- **Claude quota:** this work hit the 5-hour limit twice. Pass `--skip grok` to `review-pr` only if a pilot run needs the Cursor pool.
