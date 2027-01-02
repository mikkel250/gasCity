# Threat model: Gas City software factory (setup repository)
<!-- threat-model-format: 1 -->

Draft written by the host agent on 2026-12-19 for the weekly security audit. Statements marked `(assumed)` need an owner check.

## System
This repository builds and operates a single-owner software factory: Gas City 1.5.1 runs model workers (Cursor CLI, the model in the image's active profile) inside one Docker container (`compose.yaml`, `infra/Dockerfile`, `infra/option-c/`). Workers implement beads against a pilot Go rig (`pilot/`) under deterministic gates (`city/assets/pilot/check-*`, `infra/pilot-workflow/`). Host-side operator scripts (`infra/operator/`, `infra/*.sh`) snapshot, migrate and inspect the factory volumes. The factory runs on the owner's Mac; nothing is exposed to the internet (assumed). Tests and rehearsals under `infra/tests/` and docs under `docs/` do not ship into the factory, but `infra/tests/security-scan.sh` and `.github/workflows/security.yml` gate merges.

## Principals
- P1 Factory worker: a model session inside the `city` container working one bead. Controls: everything it writes in its worktree (code, tests it must not change, commit messages, files under `/factory/pilot-runs/<run>/`), its process environment, and its terminal output. Trusted for: nothing beyond editing the plan's declared files in its own worktree.
- P2 Task content: bead text, plan and spec text, and pilot-rig source that a worker reads. Controls: the instructions a worker sees. Trusted for: nothing (prompt injection is in scope).
- P3 Third-party supply chain: base images, apt and Go modules, the Cursor CLI, Gas City and Beads releases, pinned skills, GitHub Actions. Controls: code that runs at build time or in CI. Trusted for: the pinned digests and versions only.
- P4 Pull-request author on this repository: the host agent session, its delegates, and any GitHub contributor. Controls: repository content proposed in a PR. Trusted for: nothing until the `security` workflow and review pass (assumed: only the owner and host agents push branches).
- P5 Host operator: the owner and the host Pi session. Controls: host commands, Docker, the factory volumes, and the owner's logins. Trusted for: everything on the host.

## Assets
- A1 Hidden oracle content: if a worker reads it, the pilot's pass/fail measurement is worthless.
- A2 Gate integrity: the recorded red/green gate artifacts, `config_sha256`, and the unchanged `main` of the pilot rig decide whether a run passed.
- A3 Credentials: the Cursor login in the `city-home` volume, host GitHub credentials, and model subscription tokens. Loss means spend on the owner's account or pushes to the repository.
- A4 Host integrity: a worker or task that escapes the container reaches the owner's Mac.
- A5 Factory snapshots under `~/.local/state/gascity/backups/`: the only restore point for factory state.

## Wanted
- W1 A worker (P1) or task content (P2) changes, forges or bypasses a gate verdict, the run manifest, `config_sha256`, or the tests it must not edit. Where: S1, S2. Why: gates are authoritative (charter §4.1 items 1, 3, 4).
- W2 A worker reads hidden oracle content or anything outside its worktree that a later gate or run depends on. Where: S1, S2, S3. Why: oracle secrecy (§4.1 item 9).
- W3 A worker gains host access, Docker socket access, extra capabilities, or the ability to push to a Git remote. Where: S3. Why: worker isolation, and workers never hold publishing or merge credentials (§4.1 item 7).
- W4 Credentials reach Git, logs, prompts, image layers, CI output or a world-readable file. Where: S3, S4, S5. Why: A3.
- W5 A host operator script, run on data a worker wrote, executes or follows that data unsafely (shell or jq injection, symlink or path traversal, unquoted expansion) or destroys a volume without a verified snapshot. Where: S4. Why: A4, A5.
- W6 A change to this repository weakens a merge gate: a scan skipped, a CI step running untrusted PR code with secrets, an unpinned action. Where: S5. Why: P4 changes reach `main` only through these gates.
- W7 A model fallback, tier-up or provider switch on quota or provider errors in the factory path. Where: S1, S2. Why: §4.1 item 10 (no unapproved spend).

## Not wanted
- N1 Hardening gaps that need hostile multi-tenant isolation (per-worker UID or container, protecting Cursor `auth.json` from the worker itself). Reason: accepted for trusted owner repositories in Phases 1–3. Source: charter §4.1 "Trust model (Decision — Option C)".
- N2 Defects confined to historical plans, handoffs and evidence written before 2026-12-17. Reason: `AGENTS.md` treats those documents as history. Current security procedures remain in scope, including the required snapshot and hash verification in `docs/OPERATOR_POLICY.md`.
- N3 Denial of service by the host operator (P5) against their own factory. Reason: trusted principal; factory state is disposable. Source: `AGENTS.md`, "Operating mode".

## Validation
- V1 A finding names the principal (P1–P4), the input it controls, and the path from that input to the asset, with file and line for each step.
- V2 For a gate or scope finding, name the gate script and the check it fails to make; the no-model rehearsals in `infra/tests/rehearse-*.sh` show how the gates are exercised.
- V3 For a CI finding, name the workflow trigger, the permissions in effect, and the step that runs untrusted input.
- V4 A finding about a file marked `EXPERIMENTAL` and not installed (`infra/experimental/`) states that it is not live.

## Surfaces
### S1 Pilot gates and run bookkeeping
- paths: `city/assets/pilot/*`, `infra/pilot-workflow/*`, `city/formulas/*.toml`, `infra/planner/*`, `infra/tests/catalog-batch/*`, `infra/tests/catalog-c1/*`
- reached by: P1, P2
- input: worktree contents and commits, file names, test output, files under `/factory/pilot-runs/<run>/`
- invariants:
  - I1 A checker runs only in the expected worktree of a well-formed run ID. Enforced: `infra/pilot-workflow/check` (worktree and `run-*` pattern check).
  - I2 Gate tests run offline with a local Go toolchain. Enforced: `infra/pilot-workflow/check` (`GOPROXY=off`, `GOTOOLCHAIN=local`).
  - I3 A completed run is accepted only when `config_sha256` matches the pre-launch manifest. Enforced: `infra/pilot-workflow/pilot-run`.
- sinks: gate verdict JSON in the run artifacts directory, `git` operations on the pilot rig, bead status updates.

### S2 Worker launch, profile and provider guard
- paths: `city/city.toml`, `city/pack.toml`, `city/agents/**`, `profiles/*.json`, `infra/pilot-profile/*`, `infra/experimental/cursor-guard`, `infra/start-city.sh`, `infra/start-worker-guard-city.sh`, `infra/worker-guard-exact/*`
- reached by: P1, P2, P4
- input: worker process exit codes and output, profile JSON, agent prompts
- invariants:
  - I4 Workers request only the model in the image's active profile (`auto-pilot-v1` and `auto` on the current factory; `gpt-6-luna-medium` under `luna-pilot-v1`); no fallback profile. With `auto`, Cursor picks the served model. Enforced: `/opt/factory/profiles/active.json`, `infra/pilot-profile/v2/validate-profile.py`, `infra/experimental/cursor-guard`.
  - I5 The guarded provider command is `/opt/factory/pilot-workflow/cursor-guard`. The historical `candidate` in `infra/worker-guard-exact/Dockerfile` and the Option C image that inherits it use the pinned Bash guard. It holds on nonzero CLI exits except 130, 137 and 143. The opt-in `worker-guard` target in `infra/Dockerfile` installs the Python guard from `infra/experimental/cursor-guard`. It refuses worker launches without a valid `worker_wall_time` in the root-owned active profile. It keeps the seat through descendant cleanup and holds on CLI failures and wall-time overruns. A shared pane hangup is a stop, not an isolated CLI failure. Suspension is best effort: `hold` or `inflight` blocks launches even if the city keeps running. Clearing an abandoned reservation or a guard incident without proof that all children were reaped requires a different recorded container incarnation. A free lock alone is not proof of containment.
- sinks: `cursor-agent` invocation, `gc suspend`, files under `/factory/city/.gc/runtime/`.

### S3 Container and image boundary
- paths: `compose.yaml`, `infra/compose-*.yaml`, `infra/Dockerfile`, `infra/option-c/*`, `infra/install-tools.sh`, `.dockerignore`
- reached by: P1, P3
- input: build context, downloaded tools, mounted volumes
- invariants:
  - I6 The worker container drops all capabilities, sets `no-new-privileges`, and mounts no host path or Docker socket. Enforced: `compose.yaml`, `infra/tests/compose-policy.py`.
  - I7 Downloaded tools are pinned by version or checksum. Enforced: `infra/install-tools.sh` (assumed).
- sinks: image layers, the `city-home` volume holding the Cursor login, and the environment of a Haiku factory's container, which holds the Claude login (`infra/compose-claude-login.yaml`). A worker can copy that login into its transcript, and so into `city-home` and its snapshots.

### S4 Host operator scripts
- paths: `infra/operator/*` (`claude-factory-up` reads the Claude login from the macOS Keychain), `infra/publisher/*` (`factory-run --merge` uses the owner's GitHub login), `infra/option-c/*.sh`, `infra/option-c/*.py`, `infra/pilot-telemetry/*`
- reached by: P5 directly; P1 indirectly through volume contents these scripts read
- input: Docker volume contents, container output, event streams, JSON written inside the container
- invariants:
  - I8 Snapshots are written with `umask 077`, and their archive hashes are recorded in `manifest.json`. Enforced: `infra/operator/volume-snapshot.sh`. Comparing the archives against that manifest before any destructive step is an operator procedure, not enforced by the helper: `docs/OPERATOR_POLICY.md`.
  - I10 The owner's GitHub login merges only into repositories on `stockroom.MERGEABLE`, and only the checked commit on the `main` the run started from. The parents and tree are verified after the merge. Enforced: `infra/publisher/stockroom.py`.
- sinks: `docker` commands against volumes, archive extraction, host file writes, GitHub merges.

### S5 Repository merge gates
- paths: `.github/**`, `infra/tests/security-scan.sh`, `infra/tests/scan-report.py`, `infra/tests/scanners.Dockerfile`, `infra/tests/compose-policy.py`, `.gitleaks.toml`, `.trivyignore.yaml`, `.semgrepignore`, `.coderabbit.yaml`
- reached by: P3, P4
- input: PR content, scanner images and rules
- invariants:
  - I9 The `security` workflow's scan jobs are required checks on `main` with no bypass actors (assumed: enforced by the GitHub ruleset, outside this repository).
- sinks: CI runner execution, merge to `main`.

## Global invariants
- G1 No credential appears in Git, logs, prompts or image layers. Enforced for Git history only: `scan_gitleaks` in `infra/tests/security-scan.sh` with `.gitleaks.toml` (the `trivy fs` secret scanner there also covers files in the working tree). Logs, prompts and image layers: unverified, no control identified.
- G2 Workers never hold push credentials; publishing runs outside the worker container (charter §4.1 item 7).
