---
artifact_contract: "ce-handoff/v1"
created_at: "2026-12-14T07:54:42Z"
title: "Retry stopped preflight with the structured Docker layer check"
summary: "The runner now checks the exact Docker-init diff using Engine JSON; offline verification passed, and a supervised live retry is next."
keywords: ["gascity", "live", "stopped-preflight", "docker-init", "structured-diff", "operator"]
cwd: "/Users/mikkel250/coding/gasCity"
resume_focus: "Confirm a fresh window and run one supervised stopped preflight, leaving the guarded controller stopped and dispatch suspended."
repository: "gasCity"
branch: "fix/suspended-event-validation"
head: "b04802ba5b77572b9b03330332b813d069d9e7fd3ebc2d9955a863af08d071b8"
---

> **Historical (writable retry slice):** Read-only live preflight passed on `main` ([PR #14](https://github.com/mikkel250/gasCity/pull/14)). Resume suspended rollout from [Tier C stopped at host routing](2026-12-15-tier-c-stopped-at-host-routing.md), not this writable-retry handoff.

## Intent and boundaries

The owner wants the live retry in a **new session**. No retry was run while preparing this handoff. On resume, confirm the exact window and the temporary writable `city-data` mount before creating a probe. The [live operations plan](../plans/2026-12-13-suspended-profile-live-operations-plan.md) describes Step 1 as **read-only**; this retry is a **separately approved exception** that mounts `city-data` writable only for the one-shot store probe (beads locks). Approval of Step 1 as written does not cover that writable mount. This is still not maintenance: no controller start or recreation, install, config pairing, dispatch release, model calls, commit, or publishing. Record a Rule 1 snapshot for the same stopped window before the writable probe per `docs/OPERATOR_POLICY.md`. Only the inspected store probe opens beads locks; the follow-on postcheck mounts data read-only. Neither job mounts `city-home`.

**Operator choice:** live mounts, writable probes, and maintenance steps require a **verified Composer 2.5** supervising session per [AGENTS.md](../../AGENTS.md#host-assistant-workflow-composer-session-plans-sol-executes-by-default). Sol delegates may prepare fixtures and offline rehearsals only; they do not satisfy Tier C operator routing for live writes.

## What changed and what is verified

- The last approved retry, machine-local at `$HOME/.local/state/gascity/operator/stopped-preflight-repeat.1qT0QUVg/`, exited `1` in `prechecks` before either job was created. Its `protected-image-drift.txt` contains `C /usr`. The same entry was retained in the older run whose Bash 3.2 predicate failed to stop, so its later successful checks did not clear that gate. The controller then still had the same stopped timestamps and neither live volume had any running user. **No current Docker state was checked for this handoff.**
- The disposable comparison at `$HOME/.local/state/gascity/operator/docker-init-diff-20261213T232742Z/` used the exact guarded image. `diff-noinit.txt` is empty (`Init=<nil>`); `diff-init.txt` records `C /usr`, `C /usr/sbin`, and `A /usr/sbin/docker-init`. This explains the matching `/usr` entries seen on the live container, not arbitrary drift or changes elsewhere.
- [The current runner](../../infra/operator/live-stopped-preflight-run.sh#L36) checks the exact guarded controller and `HostConfig.Init=true` before reading Docker Engine JSON via the local socket of the selected context. It accepts no protected changes or the exact init trio, retaining protected entries in `protected-image-drift.json`. Don't restore the line-based filter or waive other drift. The store probe now emits the journal check after the Beads queries. The [read-only postcheck](../../infra/operator/live-stopped-preflight-postcheck.py) rechecks protected files, bootstrap, suspension, `city.toml`, and the journal.
- On this checkout, `bash -n` passed for the runner, all 70 Python tests and 46 suspended-event cases passed, and `git diff --check` was clean. The structured request was also exercised using real curl against a fake Engine on a Unix socket. This is offline evidence, not a live pass. All of the runner changes and this handoff remain **uncommitted**; a clean checkout at `HEAD` lacks them. The runner SHA-256 at capture was `8c9036f5e35b93644ec9d6223afc653e1d27ff8b64b8e92d9041c4e5630a28f7`.

## Inputs for the approved window

Use the [runbook command references](../../PILOT_RUNBOOK.md#command-references-for-an-approved-window) and [params example](../../infra/operator/params.example.json). Use exact local `linux/arm64` image IDs from the [pinned rollout evidence](../evidence/suspended-profile-rollout/README.md#exact-local-images-linux-arm64), not tags. The expected target is `desktop-linux`, project `gascity-factory`, service `city`, controller `/gascity-factory-city-1` (`737a974dabec…`), `gascity-factory_city-data` at `/factory`, and `gascity-factory_city-home` at `/home/factory`. Reverify the full ID, pinned images, stored stop timestamps, exclusive volume identities, and any Docker environment overrides; don't accept a new baseline to make the run pass.

Use verified private inputs under `$HOME/.local/state/gascity/operator/` (machine-local, not part of Git). These were readable at handoff creation:

| `params.json` field | Existing input and what it supplies |
| --- | --- |
| `baseline_evidence` | `stopped-preflight-20261213.WvFZbUQx/`: `volumes.expected.json`, `config.expected.json`, and `snapshot.json` are the expected mounts, installed config, and guarded preimage. Use the approved config digest, not a newly observed digest. |
| `last_live_preflight` | `guarded-live-preflight-20261213.elvXqR9K/`: `startup.event-head` and `stopped-event-recheck.json` set the stopped journal boundary; the retained range was `12011`–`12013`. |
| `install_evidence` | `worker-guard-20261208.qKeIxMma/`: `candidate.compose.json` records the approved guarded service healthcheck. |

Stage the current runner and filled `params.json` in a new `0700` operator evidence directory. Keep exact source hashes and the private parameters there. The runner writes full `docker inspect` JSON to `job-inspected.json` and `postcheck-inspected.json` (the retained files are the inspect records—not a jq boolean), validates mount mode and isolation, pauses on a TTY before each supervised `start -ai` (or set `GC_STOPPED_PREFLIGHT_AUTO_START=1` only in non-interactive automation you control). Record image, ownership label, command, read-only root, network `none`, no home mount, exact data mount and its mode, and a fresh exclusivity check before each start. After any attempted writable store probe, it always runs the read-only postcheck and records `postcheck.json` before exit, preserving the first failure exit code from the store probe or journal gate.

Accept only a zero runner exit, `result.json` marked passed, complete journal and store observations, and a successful read-only `postcheck.json` with no drift. Independently confirm both owned probes were removed, the controller stayed exited with unchanged timestamps, and both volumes have no running users. On any mismatch or ambiguous outcome, stop and retain evidence; don't retry or start the controller to fill an evidence gap.
