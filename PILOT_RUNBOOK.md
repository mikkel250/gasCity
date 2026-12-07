# Catalog CLI pilot workflows

The original pilot task is to accept surrounding whitespace on an otherwise valid catalog code: ` AB-123 ` should print `AB-123`; malformed codes, lowercase, and internal whitespace should still be rejected. Task implementations stay on run-specific branches. Nothing is pushed, merged, or published.

## Frozen comparison workload

The CLI is a test workload, not a product choice. Three independent tasks share the original Go seed (`2aff2b21b6a5fb9d9b192013db169ab83738b9b6`): normalize surrounding whitespace, implement a standalone `--help`, and validate `--quiet CODE` without printing successful output. Each task preserves baseline behavior outside its own change. In particular, quiet validation does **not** inherit whitespace normalization or `--help`.

Run `bash infra/tests/rehearse-pilot.sh catalog` to exercise the workload without a model. After installing the current image and formulas (see below), select a live task with `docker compose exec -T city pilot-run prepare --task help` (or `quiet` or `whitespace`). Preparation does not dispatch. Keep the existing `launch`/`status`/`review` sequence below. Bare `prepare` still selects whitespace from the pilot's current `main`.

For comparison, match the task ID, base and config checksum in each manifest. Keep the role model, attempt cap, gates and CLI oracle fixed; vary only the stage being studied. The historical whitespace run used a different base and gate revision, so it is context, not a matched comparison arm.

## Run one job

From a normal terminal in the repo, prepare the run:

```sh
docker compose exec -T city pilot-run prepare
```

This prints a `run-…` ID and creates two worktrees from the same commit of the pilot’s `main`. It does not send anything to a model.

When you want the factory to start, replace `RUN_ID` below with the printed ID and run this **once**:

```sh
docker compose exec -T city pilot-run launch RUN_ID
```

It prints the Gas City workflow bead ID. Launch can use Cursor allowance. The template pins `composer-2.5` for both roles; there is no fallback. Close any manual smoke session first so it doesn’t occupy the worker seat.

```sh
docker compose exec -T city pilot-run status RUN_ID
docker compose exec -T city pilot-run wait RUN_ID --timeout 15m
docker compose exec -T city pilot-run review RUN_ID
```

Use `status` while the workflow runs; allow time for the controller to reconcile. The two repeated task titles are the model’s attempt and the controller’s check. `wait` uses a bounded `gc events --watch` subscription matching the exact root ID, workflow kind and run ID, then re-checks authoritative root identity, status and the green gate. An event alone never proves success. Default watch timeout is `30m`; override with `--timeout 15m`. Positive ASCII-unit durations such as `250ms`, `1.5s` and `1m30s` are supported (`ns`, `us`, `ms`, `s`, `m`, `h`); zero, negative, malformed or zero-effective-nanosecond durations are rejected.

Exit status is `0` for pass with passing green evidence, `1` for closed non-pass (including cancellation), `2` for timeout with the authoritative workflow still open, and `3` for invalid/unavailable or inconsistent state (including pass without passing green evidence), event-command failure or interruption. Timeout is not a failed workflow: after the bounded watch, a final authoritative read can still settle pass or non-pass. INT/TERM to the waiter stops and reaps its watcher and removes temporary files; it does **not** cancel the workflow. Launch saves a pre-dispatch `events_after` cursor. For legacy runs without it, `wait` checks state again after capturing the current cursor, closing the read/subscription race without polling. On timeout or exit `3`, use `status`, inspect `/factory/pilot-runs/RUN_ID/dispatch.json` and `artifacts/`, and do not relaunch an ambiguous dispatch. `review` shows the verified local diff only after pass; you decide whether to keep it. The pilot’s `main` stays unchanged.

The reviewed helper is installed in the running Linux container. The isolated regression suite passed all 82 assertions on macOS Bash 3.2 and Linux Bash; both scripts passed `bash -n`. Run `bash infra/tests/wait-pilot-unit.sh` with Bash, jq and Python 3; no city or model is needed. Installed-command smoke checks returned pass for two existing completed runs. These checks and historical event replay do **not** prove fresh event delivery or numeric cursor continuity across event-store rotation/restart. Cancellation coverage uses a cooperative isolated watcher, not arbitrary uncooperative descendants or hangs in synchronous API reads. Launch ordering and ambiguous-launch recovery were preserved, not newly exercised in this verification. ShellCheck was unavailable. Streaming shell output is not a Pi model-turn notification; that integration remains unverified.

## What the city does

1. The test author commits only `main_test.go` in the `tests` worktree. The red check rejects additional paths or changed existing test lines, and expects exactly the named test to fail for the selected task’s assertion. A passing test, build error, or unrelated test failure is not a valid red result.
2. The red check fast-forwards the separate `implementation` worktree to the accepted test commit. Only then can the implementer claim its bead. The implementer commits a `main.go`-only change on top of that exact test commit.
3. The green check tests a clean export of the commit, builds the CLI, and runs an independent set of inputs and exit-code checks. It rejects edits to the accepted tests, any other committed path, and unexpected worktree changes. A failed gate does not generate another model attempt or advance to review.

The formula supplies the selected task’s instructions. The [checks](infra/pilot-workflow/check) live outside the pilot repo, and review is against the checked commit, not whatever later happens to be in the worktree. These are engineering checks for a trusted, disposable pilot; the roles and controller share a container user, so this is not an OS-level trust boundary for hostile code or agents.

## Inspect or stop

Each run’s worktrees, `manifest.json`, `dispatch.json`, and `artifacts/` live under `/factory/pilot-runs/RUN_ID` inside Docker. The manifest records the base commit, profile, config checksum, requested model, tool versions, and skill revision. Gas City records workflow and attempt status. Actual model served and billed usage are not inferred from the configured slug. Check the Cursor dashboard separately for allowance.

To inspect an **existing** run safely, use its recorded ID with `status`, `wait RUN_ID --timeout 10s` and, after pass, `review` as above. An already-completed run settles from authoritative state and green evidence without watching. These observation commands do not prepare, dispatch or cancel work; do not run `prepare` or `launch` just to inspect it.

If a gate fails, `status` shows the outcome and the worktrees are retained for diagnosis. A new run starts from `main`, not from a failed branch. For a comparison, pass the recorded base SHA to `pilot-run prepare` and compare the manifest’s config checksum too. A fresh volume creates its own rig-registration commit; its `main` is not necessarily the recorded base, even with the same Go source.

If you need to stop a live run immediately, `docker compose stop` pauses the container without deleting state. To abandon a workflow while the city is running, `gc convoy delete` previews which beads would be closed; add `--force` only if you intend to abandon that workflow. Leave off `--delete` to preserve the bead history:

```sh
docker compose exec -T -w /factory/city city gc convoy delete WORKFLOW_BEAD_ID
```

If a launch was interrupted before printing the workflow ID, check the run’s `dispatch.json`. If it is incomplete, look up the original run ID in the city store (replace `RUN_ID`):

```sh
docker compose exec -T -w /factory/city city gc bd list --all --limit 0 --metadata-field 'gc.var.run=RUN_ID' --json
```

Look for a `gc.kind=workflow` record whose `gc.formula_name` matches the run manifest. A matching root lets you inspect the original workflow with `gc bd show`; it is not a reason to launch a replacement. No match or multiple roots is inconclusive. Keep the dispatch record for diagnosis; the launcher deliberately refuses to retry an ambiguous submission.

## Provider-error diagnostic and current limitation

`bash infra/tests/probe-provider-error.sh quota` builds the separate rehearsal image and runs a synthetic failing Cursor CLI in a disposable container with no network, login or live volumes. It submits one workflow and observes at most two failed CLI starts or 120 seconds, saves evidence to the printed temporary directory, and removes the container. Exit 1 with `automatic_retry_observed` means a second startup was seen; exit 2 is inconclusive or a diagnostic/precondition error, never acceptance. Other command failures may also exit nonzero; inspect `result.json` and logs rather than interpreting the exit alone. `rate-limit` and `model-unavailable` modes exist but have not yet been exercised.

The recorded quota probe saw two `composer-2.5` invocations about 31 seconds apart with the workflow pending. No switch occurred in the observed calls, but no quota-specific stop/hold was demonstrated. This synthetic fixture does not establish the real CLI's error format or account exhaustion behavior, and stopping at the second invocation does not prove unlimited retries. Do not treat formula `max_attempts = 1` as a provider-start retry cap or broaden unattended batches until the stop behavior is resolved. No guard is installed. The [original slung-root recovery failures](docs/evidence/2026-12-07-cursor-guard/README.md) and [native cook controls](docs/evidence/2026-12-07-guard-diagnosis/README.md) are separate checkpoints. `bash infra/tests/rehearse-cursor-guard.sh quota entrypoint restart cook` reproduces passing recovery of an original **cook-created** workflow; the default `quota` control still uses sling. Both are network-disabled disposable tests, never live recovery commands. Unit checks: `bash infra/tests/cursor-guard-unit.sh` and `bash infra/tests/native-cook-unit.sh`. The live launcher still uses sling. Do not clear markers, change root status, resling, or copy the diagnostic PATH override into the live city.

If a **real** provider/quota failure occurs, do not relaunch, tier up or switch providers; preserve evidence and use the existing container pause command (`docker compose stop`, without deleting volumes) if dispatch must be stopped. Resume only after diagnosing the failure and checking the approved route/allowance.

## Operator-only helper rollout and rollback

The completed install replaced only `/opt/factory/pilot-workflow/pilot-run`; `/usr/local/bin/pilot-run` remains a symlink to it. It used root execution for this root-owned file, syntax/checksum-verified staging, preserved backups and atomic rename. City health remained HTTP 200, session locks were unchanged and no workers started. No image build, restart, `install-config`, reload or pilot launch was required. Per-run checksums, backup paths and smoke results are retained in scratch `operator-install.json` and `final-verification.json`.

For a future reviewed CLI-only replacement (run from the repo root; do not overwrite an unexpected installed version):

1. Record `docker compose ps`, `docker compose exec -T -w /factory/city city gc session list` and the city health response. Verify `docker compose exec -T city readlink /usr/local/bin/pilot-run` is `/opt/factory/pilot-workflow/pilot-run`. Record host `shasum -a 256 infra/pilot-workflow/pilot-run` and installed `docker compose exec -T city sha256sum /opt/factory/pilot-workflow/pilot-run`; compare host bytes with the accepted review snapshot, not just an arbitrary checkout. Record the actual installed preimage for rollback: in the completed install it differed from the host pre-fix snapshot.
2. As root (`docker compose exec -T --user root city sh -ec '…'`), choose a unique backup name under `/root/operator-backups/`, create that directory if needed, and `cp -p /opt/factory/pilot-workflow/pilot-run "$BACKUP"`. Record its checksum and verify it matches the pre-install file. Keep this root-owned, metadata-preserving backup; the completed install also kept a volume-backed copy under `/factory/operator-backups/`, owned by `factory` because of volume permissions.
3. Require an unused staging path, then copy **only** the reviewed host helper: `docker compose cp infra/pilot-workflow/pilot-run city:/tmp/pilot-run.staged`. As root, run `bash -n /tmp/pilot-run.staged`, compare `sha256sum /tmp/pilot-run.staged` with the accepted host hash, and set mode `0755`; confirm owner `root:root`. Confirm staging and target share a filesystem (`stat -c %d` on each). Only then run `mv /tmp/pilot-run.staged /opt/factory/pilot-workflow/pilot-run` as root. If any check fails, stop without replacing the target; remove the stage.
4. Verify installed hash, `0755` mode, `root:root` owner and unchanged symlink. Use `pilot-run status` and `pilot-run wait RUN_ID --timeout 10s` via Compose for a recorded completed run, not a new launch. Recheck health and sessions against the baseline and remove any staging leftovers.

To roll back **only this helper**, select the recorded root-owned backup (set `BACKUP` to its exact path inside the container). Require an unused rollback staging path. As root, `cp -p "$BACKUP" /tmp/pilot-run.rollback`, verify the staged checksum against the recorded pre-install hash, run `bash -n /tmp/pilot-run.rollback`, and check owner/mode and same-filesystem placement as above. Then `mv /tmp/pilot-run.rollback /opt/factory/pilot-workflow/pilot-run`; verify the restored hash, symlink, health and existing-run `status`. Do not restore the whole workflow directory or change live config/state. The root backup, like the replacement, is in the container’s writable layer; preserve it separately before recreation. Rollback is available by this file-replacement method; an actual rollback/reinstall cycle was not part of the completed verification.

## Reproduce the setup

Host `infra/pilot-workflow/pilot-run` already contains the reviewed helper. The Dockerfile copies the workflow directory into the image and creates the command symlink, so a future authorized rebuild includes it without relying on the running container’s replacement. The operator-only install did not update the existing image: recreating from that old image would revert the helper. A CLI-only update needs no `install-config`; use it only when installing formula/template changes.

Fresh city volumes seed the pilot config from the image. For a separately authorized image/config upgrade on an existing city, close any finished smoke conversations before rebuilding: Gas City can resume an old conversation after a restart if it was merely asleep. Then build the image and, if installing new pilot config, install those files into the live volume once:

```sh
docker compose up --build --wait --wait-timeout 180
docker compose exec -T city pilot-run install-config
```

`install-config` adds the pilot formulas, two roles and check entrypoints and updates the bootstrap cap. It refuses to overwrite a locally edited pilot file. Gas City 1.5.1 counts the native deterministic control dispatcher as a session, so the workspace cap is two: dispatcher plus one model seat for the sequential workflow. The helper only launches one pilot workflow at a time.

The image verifies and extracts two skills from a pinned Superpowers revision: test-driven development and verification before completion. Gas City 1.5.1 does not copy skills into Cursor’s discovery directories. The role instructions instead tell Cursor to read the pinned `SKILL.md` files directly from `/opt/factory/pilot-workflow/skills/`. The stock Superpowers formula and CE are not imported.

Run `bash infra/tests/rehearse-pilot.sh` for the gates, `bash infra/tests/rehearse-pilot.sh isolation` for scope and failed-run isolation, or `bash infra/tests/rehearse-pilot.sh restart` for the restart drill. These replace Cursor with a fixture in a disposable container with no network or access to live volumes. The isolation suite rejects a test edit and a separate non-test out-of-scope file, retains failed commits plus injected dirty/untracked residue, then checks that a successor starts clean at the same base/profile/config and passes without inheriting either failed commit. Failed runs remain unreviewable and `main` remains unchanged. This is engineering isolation for the disposable pilot, not a hostile-worker sandbox. The restart drill restarts after the implementer claims its bead but before it writes anything; it checks that a second launch is refused and the original workflow reaches a reviewable commit. It does not establish recovery from partial edits or an unreported commit.
