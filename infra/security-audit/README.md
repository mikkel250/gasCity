# Weekly security audit

A host-side, scheduled audit of this repository with [cloudflare/security-audit-skill](https://github.com/cloudflare/security-audit-skill), pinned at `ff8913ca9000`. It is not a merge check: results vary between runs and about half of the medium and low findings are noise. Treat findings as leads and verify each against the source, like any review input.

## What runs

- `run-audit` (host): clones `origin/main` into `~/.local/state/security-audit/runs/<time>-<mode>-<commit>/`, builds the upstream container image with a pinned Claude Code, and runs `pipeline.sh` inside it through the upstream `containers/run.sh`. The repository is mounted read-only; output stays in that run directory and never in Git.
- `pipeline.sh` (container): a deterministic driver, not an agent. It runs the self-test of the agent limits, the unit review, the second check of every finding, cross-unit round 1 with the second check of its new findings, and the final report (`out/FINAL-REPORT.md`). The dependency check, history lens, variant search and chain step do not run; the final report lists them as gaps.
- `install-schedule`: a launchd job, Sundays 03:30. Rerun it after changing either script. It installs `run-audit` and `pipeline.sh` together under `~/.local/state/security-audit/bin/` and switches the launcher in one rename without unloading the job. Runs already in progress keep their original copy. The job doesn't depend on the branch the main checkout has out. `--scheduled` runs a full audit when there is no baseline or on the first run of a month, else an incremental audit of changed units against `~/.local/state/security-audit/baseline.json`. The baseline updates only after a run that finished every step.

`THREAT-MODEL.md` at the repository root is read by every unit packet.

The upstream planner never reviews files under test directories, so `infra/tests/` (including the merge-gate scripts `security-scan.sh` and `compose-policy.py`) is outside this audit. Changes there follow the PR policy in `AGENTS.md`: loosening a scan or touching `compose-policy.py` or its Compose snapshot is owner-merge, while adding scanners, rules or self-test cases is an ordinary PR. `review-pr --full` applies only to its own scope in `AGENTS.md`.

Only one audit runs at a time: `run-audit` holds a kernel lock (`lockf`) on `~/.local/state/security-audit/.lock`, which the system releases when the process ends, even after a crash. The lock doesn't cover the Docker daemon, so `run-audit` also refuses to start while an audit container is still running, for example after the launcher was killed. It finds them by the image ID and by a `gascity.security-audit` label on its builds, so containers from builds with older pins count too. Git network steps (skill clone, `origin` fetch) never prompt (terminal, askpass or SSH) and are killed after 10 minutes, so a stalled fetch can't hold the lock. Each run gets its own directory, even when two start in the same second.

Offline tests: `bash infra/tests/security-audit-unit.sh`.

## Cost and stopping

Model: `claude-opus-5-5` at effort `high`, on the Claude subscription. `advise.cjs` estimated a full audit of this repository at about 26 agents and 0.6 hours; this pipeline runs fewer. There is no way to read the weekly meter ahead of time, so the job relies on stopping: any agent without a reply (provider, quota, rate-limit or auth error included) stops the run with `out/STOPPED`, keeps partial output, and never retries with another model or route.

The other frontier family (OpenAI) does not alternate in yet: the upstream kit's `codex` harness does not work in Docker, and the OpenCode route with a subscription login is untested.

## Credentials

The container gets one variable, `CLAUDE_CODE_OAUTH_TOKEN`, by name only. `run-audit` reads it from the macOS Keychain and unsets `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` first, so metered keys never reach the container. One-time owner setup:

```sh
claude setup-token          # browser login; prints a long-lived subscription token
security add-generic-password -a "$USER" -s gascity-security-audit-claude -w
# paste the token at the prompt (it does not enter shell history)
```

The container has open network egress (upstream default). It holds the token but no repository write access and no host home or Docker socket. While it runs, anyone who can run `docker inspect` on the local Docker Desktop engine can read the token from the container's environment; on this single-user Mac that is the owner. `run-audit` uses the `docker` engine and the image ID recorded from its own build, and refuses to run unless the selected context (`desktop-linux`, or `SECURITY_AUDIT_DOCKER_CONTEXT`) points at Docker Desktop's local socket; it checks this before the build and before reading the Keychain. The staged repository holds only `origin/main` and its history, with no other branches, tags or remotes from the checkout.

Agents run in batches of 4, each batch a separate `run-agents.cjs` call: upstream drains its whole queue before it reports a failure, so batching caps how many agents start after a provider error. Completeness is read from the merge outputs (`report/findings.json`, `report/cross-unit.json`), not from the final report's gap list: a unit not reviewed, a finding without a verdict, a check prompt without a usable reply, or a cross-unit item left unanswered writes `out/INCOMPLETE` and keeps the old baseline. The unit-review part is checked before the cross-unit pass, so an incomplete unit review stops before spending more agents. The final report's gaps are informational, since this pipeline skips some passes on purpose.

## Commands

```sh
infra/security-audit/run-audit --dry-run      # clone and stage only
infra/security-audit/run-audit --full         # baseline run
infra/security-audit/install-schedule         # weekly job; --uninstall removes it
```

Use the same settings when refreshing the scripts. To change launchd settings, wait until the audit is idle, run `install-schedule --uninstall`, then reinstall with the new settings. If registration fails, fix the error and rerun the installer. Launchd won't replay a slot missed while the job was unloaded. Run `infra/security-audit/run-audit --scheduled` once to catch up.
