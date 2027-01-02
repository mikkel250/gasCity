# Catalog CLI pilot workflows

**Live factory:** On the Docker context in the [current factory record](FACTORY_SETUP.md#current-factory), plain `docker compose` from the repo root defaults to `gascity-factory-auto-v5` and its qualified local image, which runs [`auto-pilot-v1`](#auto-batch-image). Clear any rehearsal overrides (`COMPOSE_FILE`, `COMPOSE_PROJECT_NAME`, and `GASCITY_FACTORY_IMAGE`) before running the live examples. Agents may launch within the included Cursor allowance (`AGENTS.md`). The original guarded install and its rollback instructions are historical.

The original pilot task is to accept surrounding whitespace on an otherwise valid catalog code: ` AB-123 ` should print `AB-123`; malformed codes, lowercase, and internal whitespace should still be rejected. Task implementations stay on run-specific branches. Nothing is pushed, merged, or published.

## Frozen comparison workload

The CLI is a test workload, not a product choice. Three independent tasks share the original Go seed (`2aff2b21b6a5fb9d9b192013db169ab83738b9b6`): normalize surrounding whitespace, implement a standalone `--help`, and validate `--quiet CODE` without printing successful output. Each task preserves baseline behavior outside its own change. In particular, quiet validation does **not** inherit whitespace normalization or `--help`.

Run `bash infra/tests/rehearse-pilot.sh catalog` to exercise the workload without a model. On the current factory, select a live task with `docker compose exec -T city pilot-run prepare --task help` (or `quiet` or `whitespace`). Preparation does not dispatch. Keep the existing `launch`/`status`/`review` sequence below. Bare `prepare` still selects whitespace from the pilot's current `main`.

For comparison, match the task ID, base and config checksum in each manifest. Keep the role model, attempt cap, gates and CLI oracle fixed; vary only the stage being studied. The historical whitespace run used a different base and gate revision, so it is context, not a matched comparison arm.

## Run one job

From a normal terminal in the repo, prepare the run:

```sh
docker compose exec -T city pilot-run prepare
```

This prints a `run-…` ID and creates two worktrees from the same commit of the pilot’s `main`. It does not send anything to a model.

Replace `RUN_ID` below with the printed ID and run this **once** (it uses included Cursor allowance):

```sh
docker compose exec -T city pilot-run launch RUN_ID
```

It prints the Gas City workflow bead ID. Launch can use Cursor allowance. The active profile sets the model for both roles (`auto` on the current factory, `composer-2.5` on a Composer image); there is no fallback. Close any manual smoke session first so it doesn’t occupy the worker seat.

```sh
docker compose exec -T city pilot-run status RUN_ID
docker compose exec -T city pilot-run wait RUN_ID --timeout 15m
docker compose exec -T city pilot-run review RUN_ID
```

Use `status` while the workflow runs; allow time for the controller to reconcile. The two repeated task titles are the model’s attempt and the controller’s check. `wait` uses a bounded `gc events --watch` subscription matching the exact root ID, workflow kind and run ID, then re-checks authoritative root identity, status and the green gate. An event alone never proves success. Default watch timeout is `30m`; override with `--timeout 15m`. Positive ASCII-unit durations such as `250ms`, `1.5s` and `1m30s` are supported (`ns`, `us`, `ms`, `s`, `m`, `h`); zero, negative, malformed or zero-effective-nanosecond durations are rejected.

Exit status is `0` for pass with passing green evidence, `1` for closed non-pass (including cancellation), `2` for timeout with the authoritative workflow still open, and `3` for invalid/unavailable or inconsistent state (including pass without passing green evidence), event-command failure or interruption. Timeout is not a failed workflow: after the bounded watch, a final authoritative read can still settle pass or non-pass. INT/TERM to the waiter stops and reaps its watcher and removes temporary files; it does **not** cancel the workflow. Launch saves a pre-dispatch `events_after` cursor. For legacy runs without it, `wait` checks state again after capturing the current cursor, closing the read/subscription race without polling. On timeout or exit `3`, use `status`, inspect `/factory/pilot-runs/RUN_ID/dispatch.json` and `artifacts/`, and do not relaunch an ambiguous dispatch. `review` shows the verified local diff only after pass; you decide whether to keep it. The pilot’s `main` stays unchanged.

If a single-bead run failed and its `artifacts/red.json` or `green.json` says `infrastructure`, the gate gave no verdict. The `reason` says why: the gate could not write its test logs, or could not prepare the approved base for comparison, or the base failed its own tests or build there too. Usually the fault is in Go or the disk, but this does not prove the commit innocent: its own code runs before the base does, as the same user. Read `artifacts/red-base.log` or `green-base.log`, which holds the base's output, before you excuse the worker. Then fix the fault and start a new run. `review` and `wait` rerun the green gate, and keep that record and log in the run's `green-recheck-*` directory.

The reviewed helper is installed in the running Linux container. The isolated regression suite passed all 82 assertions on macOS Bash 3.2 and Linux Bash; both scripts passed `bash -n`. Run `bash infra/tests/wait-pilot-unit.sh` with Bash, jq and Python 3; no city or model is needed. Installed-command smoke checks returned pass for two existing completed runs. These checks and historical event replay do **not** prove fresh event delivery or numeric cursor continuity across event-store rotation/restart. Cancellation coverage uses a cooperative isolated watcher, not arbitrary uncooperative descendants or hangs in synchronous API reads. Launch ordering and ambiguous-launch recovery were preserved, not newly exercised in this verification. ShellCheck was unavailable. Streaming shell output is not a Pi model-turn notification; that integration remains unverified.

### Option C verification

`bash infra/tests/rehearse-option-c.sh` tests a separate exact-image derivative on fresh, disconnected volumes with fake Cursor. Its run acceptance adds `dispatch.json.pre_launch`: `wait` and `review` return exit `3` on drift in `refs/heads/main`, `config_sha256`, or protected formula provenance, or if launch evidence is missing or invalid. `status` still shows raw GC state; a closed `pass` there does not override the verifier. Preserve the dispatch, worktrees and artifacts after a refusal; do not rewrite the snapshot or relaunch to obtain a pass.

Option C cannot retroactively verify pre-Option-C dispatches. `install-config` is not a migration for existing volumes. See [the isolated verification and limitations](docs/evidence/2026-12-08-option-c/README.md).

### Versioned profile verification

The [Composer pilot baseline](profiles/composer-pilot-v1.json) is baked into a separate Option C derivative. `prepare` checks the active GC configuration against it before allocating worktrees. `launch` verifies the same identity before native cook; terminal `wait` and `review` require the current profile, prepared manifest, and pre-launch snapshot to agree, in addition to Option C's `main` and `config_sha256` checks. `profile_sha256` covers the exact JSON bytes; `config_sha256` covers the wider pilot inputs. Earlier manifests and dispatches lack the required profile identity, so this derivative cannot verify them. Do not edit old records to make them pass.

Reproduce the [offline fresh-volume profile checks](docs/evidence/2026-12-08-pilot-profile/README.md) with `bash infra/tests/rehearse-pilot-profile.sh`. The current factory did not import old volumes or use the [historical suspended migration procedure](docs/evidence/suspended-profile-rollout/README.md).

## Claude Code image and subscription login

The `factory-claude` Docker target adds the pinned CLI. It does not activate a Claude profile or change the default Cursor image. To check the CLI without any login, network, or factory mounts:

```sh
image=$(docker build --quiet -f infra/Dockerfile --target factory-claude .)
(unset CLAUDE_CODE_OAUTH_TOKEN; bash infra/operator/claude-offline \
  "$image" /opt/claude/claude --version)
```

**Owner only:** Run `claude setup-token` once in a private, unrecorded terminal, approve with the Claude subscription, and paste the printed token into a dedicated macOS Keychain entry. Do not reuse the security-audit token.

```sh
security add-generic-password -a "$USER" -s gascity-factory-claude -w
```

Leave the token in Keychain. Only [`claude-factory-up`](#install-and-qualify-a-haiku-factory) reads it, when it starts a Haiku factory. `claude-offline` above is for checks without a network. Do not put the value in commands, shell profiles, `.env`, Compose files, build inputs or run evidence. Do not dump the container's environment, print a full `docker inspect` of a container that holds the token, or run `docker compose config` with it set: each shows the value.

**Remove or revoke:** Remove every container that holds the token; stopping one is not enough, because a stopped container keeps its environment. For a Haiku factory, settle its work and run `docker --context desktop-linux compose -p PROJECT down`, without `--volumes`, which keeps its state. Then run `security delete-generic-password -a "$USER" -s gascity-factory-claude`. The volumes and [snapshots](docs/OPERATOR_POLICY.md) of a Haiku factory [may still hold a copy](#install-and-qualify-a-haiku-factory). Removing the container and the Keychain item doesn't revoke the token on Anthropic's side. In Claude account security settings, sign out the corresponding session if you can identify it; contact Anthropic Support to confirm revocation if it cannot be identified or the token was exposed. [Individual revocation of `setup-token` tokens is not documented](https://github.com/anthropics/claude-code/issues/119211); minting another token does not revoke the old one.

## Phase 1b batch dispatch

The [Catalog plan](docs/plans/phase-1b-catalog-batch.md) is a fixture, not an approved dispatch manifest. The [C1–C6 rehearsal](infra/tests/catalog-batch/README.md) used fake workers; the commands above operate single-bead pilots. The current factory runs a [batch image](#batch-image-build-install-and-roll-back) that runs a plan natively; the first accepted live batch was `run-cUl6bVFV` ([evidence](docs/evidence/2026-12-29-phase-1b-live-batches.md)). Do not use the rehearsal launcher against the live factory.

Before an unattended batch, verify the approved manifest and base, native red and green gates, per-bead attempt and worker wall-time limits, the one-seat and workflow limits, and the stop/recovery steps below. The fake-edit timeout and `pilot-run wait --timeout` do not enforce worker wall time. Run the [gate canaries](#gate-canaries) before live dispatch. Live acceptance also needs the external oracle and a host-side integration and publishing path that stops at an open PR.

Follow [charter §9](gas_city_software_factory_setup_brief.md#9-failure-handling-and-limits) and the [operator hard stops](AGENTS.md#hard-stops-ask-the-owner-first):

- The test author can add public tests in the test stage. The implementer chooses how to implement within the bead's `Files`; neither role changes accepted tests, the spec, the plan, factory configuration, or the bead queue.
- The planner can split, deduplicate, or propose fix and integration beads within the approved scope. Keep replacement lineage and the existing attempt budget. Stop the bead and its dependents when the qualified gate policy says to stop; do not create a new bead to repeat the same work with a fresh budget.
- Escalate changes to an approved spec, accepted tests, gates or profiles to the owner, along with any operator hard stop. On a provider or quota error, stop dispatch and preserve the evidence; do not switch models or providers. Follow the separate acknowledgement and recovery steps below before any resume.

Who decides what during a batch:

> **Workers decide** how to do the work inside their bead's `Files` or test file. They never edit accepted tests, the spec, the plan, gates or factory config, and never create beads.
> **The planner decides** how to split an approved spec into beads, their order and their `Files`. It can't add scope.
> **The factory retries** a quality failure once per step, and infrastructure failures within the gate's own limit. It never changes a model or a limit to get a pass.
> **The batch stops for the operator** on a provider or quota error, a wall-time overrun, a gate that can't reach a verdict, or a change to `main` or the config hash.
> **The batch stops for the owner** when a bead fails a step twice, and for any change to the spec, accepted tests, gates or profile. The `AGENTS.md` hard stops always apply.

### Plan a batch

For Haiku, use the [stockroom command](#from-a-stockroom-spec-to-an-open-pr) below. The following example is for Cursor.

The [planner runner](infra/planner/README.md#planner-runner) makes one call on the included Cursor allowance to the model named by the image's active profile (`composer-2.5`, `auto` on the [Auto image](#auto-batch-image), or `gpt-6-luna-medium` on the [Luna image](#luna-batch-image)), in a disposable read-only container that gets only an export of the base commit, the spec, the plan schema and the CLI login file. It has made live calls on Auto, and on Luna on December 29, 2026: twice the Luna CLI exited 1 with `Checkpoint persistence failed`, a fault that comes and goes, and in the one call that finished, preflight refused both answers. Take a quota snapshot before and after it.

The image and the login volume come from the same running Compose `city` container, which must run a [batch image](#batch-image-build-install-and-roll-back): the pinned Option C image has no active profile, so the runner refuses it (`invalid_profile`). The block stops, with no model call, if there isn't exactly one container or one volume at `/home/factory`.

```sh
(
set -eu
CITY=$(docker compose ps -q city)
[ "$(printf '%s' "$CITY" | grep -c .)" = 1 ] || { echo 'need exactly one city container' >&2; exit 1; }
IMAGE=$(docker inspect --format '{{.Image}}' "$CITY")
LOGIN=$(docker inspect --format '{{range .Mounts}}{{if and (eq .Type "volume") (eq .Destination "/home/factory")}}{{println .Name}}{{end}}{{end}}' "$CITY")
[ "$(printf '%s' "$LOGIN" | grep -c .)" = 1 ] || { echo 'need exactly one volume at /home/factory' >&2; exit 1; }
mkdir -p ~/.local/state/gascity/planner
python3 infra/planner/runner.py \
  --repo /path/to/gascity-catalog-pilot \
  --base-commit 2aff2b21b6a5fb9d9b192013db169ab83738b9b6 \
  --spec infra/planner/specs/catalog-batch-v1.md \
  --image "$IMAGE" --login-volume "$LOGIN" \
  --output ~/.local/state/gascity/planner/"$(date -u +%Y%m%dT%H%M%SZ)"
)
```

Exit 0 leaves an accepted `plan.json`; record its `plan_sha256` from `planner-run.json` yourself, since later checks compare against the operator's copy. Exit 3 means the planner blocked the spec: take the questions in `plan.json` to the owner and don't answer them yourself. Exit 2 is a refusal, and `planner-run.json` gives the reason.

A plan's planner model is the one in its `planner-run.json`, not the profile of the run that uses it: a batch may use a plan accepted earlier on another profile, and `prepare` doesn't compare the two. Keep `planner-run.json` with the run's evidence. This shows the profile, the requested model, the name the CLI reported and the plan hash:

```sh
jq -r '[.profile, .requested_model, .attempts[-1].reported_model, .plan_sha256] | @tsv' planner-run.json
```

The runner retries once, and only when the answer is not valid JSON or fails preflight. After a timeout, a nonzero CLI exit, a wrong reported model or a non-login key source, keep the output directory, treat it as a provider failure and don't rerun to get past it. If the live planner is refused twice, the [roadmap fallback](docs/plans/frontier/roadmap-phase-1b.md#what-can-wait) is the hand-written plan, and the planner build item stays open.

### Batch image: build, install and roll back

**Installed on the current factory in its [Auto form](#auto-batch-image).** The batch image is the pinned Option C image (`sha256:fa60fe64f773243d44c02f219bf87d6c025f07d780c441a621a1e84c6e5d38e9`) plus links to `go` and `gofmt` in `/usr/local/bin`, for the login shells the worker CLIs use (only in images built from December 29, 2026 on with the links in their Dockerfile; check an installed one with `docker compose exec -T city bash -lc "command -v go"`), and one layer of whole files from one commit: the guard, `batch-stage`, the [bead judge](infra/bead_judge/README.md) and planner checks, the `catalog-batch-1` to `-8` formulas and `catalog-replay`, the worker prompts, the current [`start-city.sh`](infra/start-city.sh) with the pilot's `.gitignore`, this launcher and [`composer-pilot-v2`](profiles/composer-pilot-v2.json) as `/opt/factory/profiles/active.json`. The guard, the validator and `pilot-run` all read that one profile. `composer-pilot-v1.json` stays in the image as a record; the guard refuses it because it sets no wall time.

**Older images lack the 1 to 4 bead formulas.** `catalog-batch-1` to `-4`, the worker prompts that don't name Catalog and the validator's check of each worker step's text are only in images built from a commit that has `infra/pilot-profile/v2/formulas/catalog-batch-1.formula.toml`. The image pinned in [`compose.yaml`](compose.yaml) has them. An image built before that has seven formulas (`catalog-batch-5` to `-8`, `catalog-replay`, `catalog-cli` and `catalog-whitespace`) and the old prompts. To get the new ones, build an image, qualify it and install it on fresh volumes.

```sh
bash infra/pilot-profile/v2/build-image.sh gascity-factory-batch:composer-pilot-v2   # prints the image ID
IMAGE=sha256:IMAGE_ID
python3 -B infra/tests/test_pilot_profile_v2.py
python3 -B infra/tests/test_pilot_batch.py
infra/tests/pilot-run-v2-wait.sh "$IMAGE"
infra/tests/pilot-run-v2-config-hash.sh "$IMAGE"
infra/tests/pilot-run-v2-green-recheck.sh "$IMAGE"
infra/tests/pilot-run-v2-gc-limits.sh "$IMAGE"
infra/tests/pilot-run-v2-evidence.sh "$IMAGE"
infra/tests/start-city-v2.sh "$IMAGE"
infra/tests/pilot-run-v2-replay.sh "$IMAGE"
infra/tests/pilot-run-v2-seed.sh "$IMAGE"
python3 -m pip install --target /tmp/lane-b-deps -r infra/planner/requirements.txt
python3 infra/tests/catalog-batch/lane-b-batch --evidence /tmp/lane-b-evidence --image "$IMAGE" \
    --python-dependencies /tmp/lane-b-deps installed-full
python3 infra/tests/catalog-batch/lane-b-batch --evidence /tmp/lane-b-evidence --image "$IMAGE" \
    --python-dependencies /tmp/lane-b-deps installed-single
python3 infra/tests/catalog-batch/lane-b-batch --evidence /tmp/lane-b-evidence --image "$IMAGE" \
    --python-dependencies /tmp/lane-b-deps installed-replay
python3 infra/tests/catalog-batch/lane-b-batch --evidence /tmp/lane-b-evidence --image "$IMAGE" \
    --python-dependencies /tmp/lane-b-deps installed-planted
python3 -B -m unittest infra/tests/test_pilot_replay.py
```

The build needs the local tag `gascity-factory-option-c:composer-pilot-v1` to name the pinned image, uses no network, and fails unless the result holds exactly the staged bytes and links, root-owned. The four `installed-*` cases drive the image only through `pilot-run`, with a fake Cursor and no network: all of C1–C6 with one injected quality failure and one gate fault, one single-bead `help` pilot, one [replay](#replay-one-implementation-step) of a failed green step, and one `help` pilot beside [programs that a worker planted](#programs-planted-on-the-path). For a single-bead run, `review` and `wait` rerun the green gate, for at most 150 seconds and leaving none of its processes, and keep each rerun in its own `green-recheck-*` directory; the original `artifacts/green.json` must name the same commit and is never rewritten. A rerun that takes longer than 150 seconds is stopped and refused. See the [case list](infra/tests/catalog-batch/README.md#the-built-image).

<a id="programs-planted-on-the-path"></a>
**Programs planted on the PATH.** The first directory on the base image's PATH is `/go/bin`, where workers can write. On an image with that PATH, a program that a worker leaves there, such as `jq`, `python3`, `pilot-run` or `sh`, stands in for the real one in the single-bead gate, `pilot-run`, Gas City and, after a restart, the start command. With it the red and green gates accepted commits they otherwise refuse, and `pilot-run review` verified a forged record. The [Dockerfiles](infra/pilot-profile/v2/Dockerfile) of the batch images now set a PATH without `/go/bin`, and the gate sets its own.

- A factory gets this only when it is recreated on an image built from a commit that has that line. A restart keeps the old PATH. `docker compose exec -T city /usr/bin/printenv PATH | tr : '\n' | grep -Fx /go/bin` must print nothing: no entry may be exactly `/go/bin` (`/usr/local/go/bin` belongs there). The image pinned in [`compose.yaml`](compose.yaml) and `auto-v4`'s have the new `PATH`; the images of the other [previous factories](FACTORY_SETUP.md#previous-factories) still have `/go/bin` on theirs.
- Still affected: the stock build ([`infra/Dockerfile`](infra/Dockerfile)), which also makes the rehearsal images, and the pinned Option C image under the batch images.
- Not covered: a login shell of the `factory` user adds `~/bin` and `~/.local/bin` if a worker makes them. The workers' own CLIs use login shells; no gate, start script or command here does, except the `bash -lc` check for `go` above, which decides nothing. For a Claude worker, Gas City's session-start, prompt and compaction hooks all put `~/go/bin` and `~/.local/bin` first, so a `gc` planted there can put words in a later worker's prompt. No gate reads that.

**Install** it as a new factory on fresh volumes: follow [Option C and Composer profile: fresh volumes](#option-c-and-composer-profile-fresh-volumes) with `QUALIFIED_IMAGE` set to the printed ID. This image's active profile is v2, so where that procedure compares `profile_sha256`, use `shasum -a 256 profiles/composer-pilot-v2.json`. Qualify it with a single-bead pilot, which `review` accepts. For benchmark runs, qualify the image in a project of its own: a pilot makes a volume [unusable for them](#run-a-stockroom-task). Existing volumes are not migrated: their worker prompts differ from the new template, so `prepare` and `launch` refuse with "protected pilot layout not in use". Run the [gate canaries](#gate-canaries) on the new image ID before the first batch.

**Roll back** in this order:

1. In the batch factory, follow **Stop and verify** under [Worker-only guard](#worker-only-guard-stop-recover-or-roll-back): suspend the city, suspend each model session, and check that every worker CLI and its descendants have stopped. `gc suspend` alone only prevents new starts. If a CLI cannot be accounted for, do not switch.
2. Record the open run with `pilot-run status "$RUN"`, and `docker compose stop` the batch project. Keep its volumes as evidence.
3. Only then select the previous project name and image ID in `compose.yaml` again, as recorded in the [current factory](FACTORY_SETUP.md#current-factory) history.

Never start one factory's image on another's volumes. Before you start, check that the project and the image ID in `docker compose config` are a recorded pair. `pilot-run` refuses volumes with another layout, but not every wrong pair has one: `auto-v4` and `auto-v5` have the same layout.

### Codex batch image

[`codex-pilot-v1`](profiles/codex-pilot-v1.json) requests GPT-6 Luna at Standard speed through Codex CLI 0.180.0. Workers request medium effort, the planner high. This is not the Cursor Luna profile. [`factory-run`](#codex-logins) runs it on a ChatGPT Plus login; no live run has been done yet.

The image pins the CLI and two Luna-only catalogs (including automatic titles), and seeds the two worker seats with Gas City’s hooks and their exact trust hashes. `/etc/codex/requirements.toml` disables MCP servers and lets no saved setting name another provider or endpoint. A worker can write `~/.codex` and its seat, so before each launch `codex-guard` puts back the image’s `config.toml` and `hooks.json` and deletes everything else there except `auth.json` and `sessions`. If it can’t, it suspends the city and starts nothing. The tool-free planner gets the repository and instructions on stdin, at most 512 KiB. It checks the **requested** model in the session record and stops on a reroute in the headless event stream. Interactive worker records do not contain that reroute event. Neither record proves which model served a request.

```sh
CODEX_IMAGE=$(docker build --quiet -f infra/Dockerfile --target factory-codex .)  # needs the network once
IMAGE=$(bash infra/pilot-profile/v2/build-image.sh --codex "$CODEX_IMAGE" gascity-factory-batch:codex-pilot-v1)
infra/tests/install-tools-codex.sh
infra/tests/pilot-profile-v2-codex-image.sh "$CODEX_IMAGE"
for check in wait config-hash green-recheck gc-limits evidence replay seed; do
    "infra/tests/pilot-run-v2-$check.sh" "$IMAGE" || exit 1
done
infra/tests/start-city-v2.sh "$IMAGE"
# Install the Lane B dependencies as in the batch image checks above.
python3 infra/tests/catalog-batch/lane-b-batch --evidence /tmp/lane-b-evidence --image "$IMAGE" \
    --python-dependencies /tmp/lane-b-deps --profile codex-pilot-v1 \
    installed-full installed-single installed-planted installed-login
```

### Codex logins

`infra/operator/codex-login 1` (or `2`) signs an account in, as described in [the short guide](docs/RUN_THE_FACTORY.md#sign-in-to-chatgpt-plus-once-per-account). `--check` refreshes the login and prints plan and usage without a model call. The login lives in the Docker volume `gascity-codex-login-1` or `-2`. Only sign-in and the check before each call mount it whole. Planner, reviewer and fix planner mount one file from it, which can't refresh the login. Each launch copies that file into the factory, and it is removed when the batch is collected, or the run pauses, stops or is parked.

**Remove a login.** With no run active or paused on it:

```sh
docker --context desktop-linux volume rm gascity-codex-login-1
```

This deletes it here but doesn't end the session at OpenAI. **To revoke it,** for example after a leak, also log out of all devices in ChatGPT's settings, and sign in again where you need it. A copy in a stopped factory can stay usable until it expires. The check prints no expiry; each reading in `run.json` has it as `token_expires`.

**If a login copy can't be removed,** the command names the volume (`gascity-frun-…_city-home`) and doesn't settle the run. The next `tick` or `resume` tries again. Deleting that volume also removes it.

**What a worker does at its limit** (real CLI, guard and Gas City, offline): it stays at its prompt. Gas City nudges it after about 100 seconds, ends it after about 150, and starts another, which is refused too. This happens whether or not the worker had claimed its task, and went on for the full 36 minutes watched. The guard reported nothing wrong. In a batch step its code allows two starts and then holds, which wasn't run here. So `factory-run` reads the workers' session files at each poll and pauses at the second sighting. `infra/tests/codex/worker_limit.py IMAGE` repeats the check.

**Known gaps.**
- **A rerouted worker can't be detected.** If OpenAI answers a worker with another model, neither the session file nor the guard shows it. Planner, reviewer and fix planner do stop on a reroute.
- Workers can read their login copy while they run, as on the other routes. A copy that was removed, damaged or changed to another account stops the run at the next poll, but not one that was changed back in between. If the copy can't be read, the batch doesn't pass: it is asked again.

Offline checks: `infra/tests/codex/login.py IMAGE` (sign-in, check, copies and reviewer with the real CLI) and `infra.tests.test_factory_codex`.

### Haiku batch image (H4, offline only)

**The updated planner needs a newly built and qualified image.** [`haiku-pilot-v1`](profiles/haiku-pilot-v1.json) runs `claude-haiku-5-5` through Claude Code. Both worker roles use `low` effort; the planner and reviewer use `high`. Everything else in it equals `composer-pilot-v2`: seats, attempts, time limits, formulas and gates. [Model runs and dispatch](AGENTS.md#model-runs-and-dispatch) in `AGENTS.md` says when to start a run on it, and the [switching rules](docs/plans/2026-12-25-haiku-contingency.md#switching-rules) apply too. Never pool its results with Composer results.

Nothing selects Haiku by default. `build-image.sh` without `--haiku` builds the Composer image as before, `compose.yaml` is unchanged, and an image holds one profile. The validator accepts five profiles and nothing else: [Codex](#codex-batch-image) with `codex` and `gpt-6-luna`, `composer-pilot-v2` with `cursor` and `composer-2.5`, [`auto-pilot-v1`](#auto-batch-image) with `cursor` and `auto`, [`luna-pilot-v1`](#luna-batch-image) with `cursor` and `gpt-6-luna-medium`, and `haiku-pilot-v1` with `claude` and `claude-haiku-5-5`. It refuses another name, a mixed pair, another model, effort, permission mode or provider argument, and a city that resolves anything else. An agent on the worker provider may not name another model, arguments or environment of its own, and only Gas City's `control-dispatcher` may have its own `start_command`.

```sh
CLAUDE_IMAGE=$(docker build --quiet -f infra/Dockerfile --target factory-claude .)   # needs the network once
bash infra/pilot-profile/v2/build-image.sh --haiku "$CLAUDE_IMAGE" gascity-factory-batch:haiku-pilot-v1   # prints the image ID
infra/tests/pilot-profile-v2-haiku-image.sh "$CLAUDE_IMAGE"   # contents, refused sources, and the default build
IMAGE=sha256:IMAGE_ID
infra/tests/pilot-run-v2-wait.sh "$IMAGE"
infra/tests/pilot-run-v2-config-hash.sh "$IMAGE"
infra/tests/pilot-run-v2-green-recheck.sh "$IMAGE"
infra/tests/pilot-run-v2-gc-limits.sh "$IMAGE"
infra/tests/pilot-run-v2-evidence.sh "$IMAGE"
infra/tests/start-city-v2.sh "$IMAGE"
python3 infra/tests/catalog-batch/lane-b-batch --evidence /tmp/lane-b-evidence --image "$IMAGE" \
    --python-dependencies /tmp/lane-b-deps --profile haiku-pilot-v1 installed-full
python3 infra/tests/catalog-batch/lane-b-batch --evidence /tmp/lane-b-evidence --image "$IMAGE" \
    --python-dependencies /tmp/lane-b-deps --profile haiku-pilot-v1 installed-single installed-planted
```

The Haiku image is the same pinned Option C image plus three layers. The first holds the files of the Composer batch image with four differences: the guard is also installed as `claude-guard`, the city template routes the two worker roles to a `claude` provider that launches through that name with `--disallowedTools=Agent,Task,Workflow,Skill`, `haiku-pilot-v1` is `/opt/factory/profiles/active.json`, and the pilot's `.gitignore` also ignores `.claude/`. The second holds `/opt/claude/claude`, copied from `CLAUDE_IMAGE`; the build refuses it unless its SHA-256 is the one [`install-tools.sh`](infra/install-tools.sh) pins for the image's architecture. The third holds the `go` and `gofmt` links, as in the Composer batch image. The image sets `DISABLE_AUTOUPDATER=1` and `CLAUDE_CODE_EFFORT_LEVEL=low`, and the validator refuses to run without the second. The build itself uses no network.

- **Install** it only as a new factory on fresh volumes, as for the Composer batch image, and compare the validator's `profile_sha256` with `shasum -a 256 profiles/haiku-pilot-v1.json`. A city that a Composer image created is not migrated: the validator refuses it because its provider and agents differ from the profile.
- **Login:** start it only as described under [Install and qualify a Haiku factory](#install-and-qualify-a-haiku-factory). A plain `docker compose up` gives it no login.
- **Plans:** rebuild the batch image for the Haiku planner. Earlier Haiku images name Composer and cannot run this workflow. After qualification, set `IMAGE` in [`infra/operator/haiku.py`](infra/operator/haiku.py) to the printed batch image ID, not `CLAUDE_IMAGE`.
- **Manual probe:** the `cursor-smoke` agent stays in the city, but its guard refuses to start Cursor while the active profile names Claude (`profile launches claude through another command`).
- **Records:** `prepare` and `launch` record `haiku-pilot-v1`, its hash, `claude` and `claude-haiku-5-5` as they do for Composer, and `config_sha256` also covers `claude-guard`.
- **Quota:** a Haiku quota error pauses dispatch like any provider error; nothing switches profiles. Pause Haiku dispatch at 85% of the Claude week.

The denied tools are the ones that started a subagent on another model in the pinned CLI, tested offline against a stub. `claude-guard` refuses a launch that does not start with the profile's `args`, or that carries another tool option (exit 75, no attempt spent). They do not make other models impossible: a worker can still run the `claude` binary itself through Bash.

With no network and a fake token, the real pinned CLI, started by Gas City, got past its first-run screens to its prompt (`installed-login`). Unproven until a live run: that the subscription accepts the login, and that a real worker finishes a bead. Gas City writes its skills for a Claude worker under `.claude/` in the rig's main work tree. A rig that this image seeds ignores that directory; no gate reads that tree, and worker attempt trees stayed clean in the rehearsal.

#### Install and qualify a Haiku factory

Don't run a live Haiku batch before the live `help` pilot in step 5 has passed.

1. **Owner, once:** store the token in Keychain ([subscription login](#claude-code-image-and-subscription-login)).
2. Build the image and run its checks (above), plus the login rehearsal, which uses a fake token and no network. Keep the image ID.

   ```sh
   bash infra/tests/claude-factory-up.sh
   python3 infra/tests/catalog-batch/lane-b-batch --evidence /tmp/lane-b-evidence --image "$IMAGE" \
       --python-dependencies /tmp/lane-b-deps --profile haiku-pilot-v1 installed-login
   ```

3. Check that Claude is under 85% of its week (`claude -p '/usage'`). Then start the factory under a project name that has no containers or volumes:

   ```sh
   NEW_PROJECT=gascity-factory-haiku-v1
   infra/operator/claude-factory-up "$NEW_PROJECT" "$IMAGE"
   ```

   The script refuses a shell that has `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `CLAUDE_CODE_OAUTH_TOKEN` set, an image that does not run `haiku-pilot-v1`, and a project that already has a container on another image. If the project has any volumes, with or without a container, it reads `city-data` without write access or network and continues only if the city there starts Claude through `claude-guard`. Empty volumes, as a start that failed early can leave, are refused too: use a new project name.
4. Check the installation without a model call. The first command must print `login present`. Compare `profile_sha256` with `shasum -a 256 profiles/haiku-pilot-v1.json`.

   ```sh
   hq() { docker --context desktop-linux compose -p "$NEW_PROJECT" exec -T -w /factory/city city "$@"; }
   hq sh -c 'test -n "$CLAUDE_CODE_OAUTH_TOKEN" && echo login present'
   hq python3 -I /opt/factory/pilot-workflow/validate-profile.py
   hq /opt/factory/pilot-workflow/claude-guard status
   hq gc doctor --check config-valid,config-refs,config-semantics,controller
   ```

5. Run one live `help` pilot (H6). The last command lists the models that answered; anything but `claude-haiku-5-5` fails the qualification.

   ```sh
   RUN=$(hq pilot-run prepare --task help)
   hq pilot-run launch "$RUN"
   hq pilot-run wait "$RUN" --timeout 20m
   hq pilot-run review "$RUN"
   hq sh -c 'find ~/.claude/projects -name "*.jsonl" -exec jq -r ".message.model? // empty" {} + | sort | uniq -c'
   ```

6. Run the [gate canaries](#gate-canaries) on the image ID before the first batch, and record the factory in [`FACTORY_SETUP.md`](FACTORY_SETUP.md#current-factory). Leave the project name and image in `compose.yaml` alone: its plain `up` can't pass the login. Use `-p "$NEW_PROJECT"` on every command for this factory.

**Restart and recreate.** `docker compose stop`, `start` and `restart` keep the login. Any other command that recreates the container drops it, and workers then show `Not logged in` until their time limit. Settle running work first, then recover:

- **After `down`** (without `--volumes`), or to apply a token you replaced in Keychain: run `claude-factory-up` again with the same project and image.
- **After a plain `docker compose up`:** that also moved the project to the default image in `compose.yaml`, and `claude-factory-up` refuses a container on another image. Remove that container but keep its volumes, then start the factory again:

  ```sh
  docker --context desktop-linux compose -p "$NEW_PROJECT" down   # never --volumes
  infra/operator/claude-factory-up "$NEW_PROJECT" "$IMAGE"
  ```

**What the login exposes.** Workers can read the token, as they can the Cursor login, and can start the `claude` binary with another model from Bash. Neither is prevented. The token is in the container's environment, so `docker inspect` shows it until the container is removed. Starting the factory writes it to no volume, but a worker that prints its environment puts it in its transcript under `~/.claude`, which is on the `city-home` volume. Treat the transcripts, volumes and snapshots of a Haiku factory as if they hold the token.

**The first-run setting.** The overlay sets `hasCompletedOnboarding` in the CLI's `~/.claude.json` before the city starts. Without it the CLI ran its onboarding even with a token; offline it exited and the guard held the factory. The CLI also asks whether to trust the worker's directory, but Gas City 1.5.1 answered that itself.

### Auto batch image

**When to use it:** [Model runs and dispatch](AGENTS.md#model-runs-and-dispatch) in `AGENTS.md` sets the order of models. On December 29, 2026 Cursor's own pool reached 100% in the middle of a batch. Auto then drew on the separate third-party pool, which rose from 84.5% to 92.2% over four worker launches.

**This is the [current factory's](FACTORY_SETUP.md#current-factory) image**, on `gascity-factory-auto-v5`. A live single-bead pilot and one live batch passed on it on January 1, 2027 ([evidence](docs/evidence/2027-01-01-auto-v5-install.md)). Older builds of this image are on `gascity-factory-auto-v1`, `-v2`, `-v3` and `-v4`, all [previous factories](FACTORY_SETUP.md#previous-factories). [`auto-pilot-v1`](profiles/auto-pilot-v1.json) is `composer-pilot-v2` with the model `auto` for both worker roles and the planner: Cursor picks the model for each call. The owner approved it for test and development runs, such as when the Composer pool is used up. It uses the same included Cursor allowance, CLI, login and `cursor-guard`. Never change the profile inside a run or batch.

**Results name no model.** A run records `requested_model: auto`, which says nothing about which model did the work, and different calls in one run may use different models. Don't pool Auto results with Composer or Haiku results, and don't cite them as evidence about any model.

```sh
bash infra/pilot-profile/v2/build-image.sh --auto gascity-factory-batch:auto-pilot-v1-candidate   # prints the image ID
infra/tests/pilot-profile-v2-auto-image.sh   # contents, and the default build is still Composer
IMAGE=sha256:IMAGE_ID
infra/tests/pilot-run-v2-wait.sh "$IMAGE"
infra/tests/pilot-run-v2-config-hash.sh "$IMAGE"
infra/tests/start-city-v2.sh "$IMAGE"
python3 infra/tests/catalog-batch/lane-b-batch --evidence /tmp/lane-b-evidence --image "$IMAGE" \
    --python-dependencies /tmp/lane-b-deps --profile auto-pilot-v1 installed-single installed-planted
```

Install it only as a new factory on fresh volumes, as for the Composer batch image, and compare the validator's `profile_sha256` with `shasum -a 256 profiles/auto-pilot-v1.json`. A city that a Composer image created is not migrated. The current factory's image is tagged `gascity-factory-batch:auto-pilot-v1-auto-v5`; `gascity-factory-batch:auto-pilot-v1` still names `auto-v1`'s. Build under a candidate tag, and don't move the tag of a kept factory's image.

[Plan a batch](#plan-a-batch) on this image asks for `auto`, because the runner takes the model from the image's active profile. `planner-run.json` records `requested_model: auto` and whatever name the CLI reported.

**Never swap this image and a Composer image on existing volumes.** The city config on the volume keeps the old model, and `cursor-guard` refuses every launch whose `--model` is not the active profile's (`launch must carry --model auto exactly once, as the profile does`). It exits 75 before it reserves the seat, so no attempt is spent, but an open batch gets no worker until the matching image is back.

The live pilots show that the pinned CLI accepted the interactive worker launch with `--model auto` on this account. The `--print` planner call has also run live; the CLI reported the model as `Auto`.

### Luna batch image

**Installed on `gascity-factory-luna-v2`, a [previous factory](FACTORY_SETUP.md#previous-factories).** That image lacks the worker prompt changes made since, so build and qualify a new one on fresh volumes for new Luna runs. Live single-bead pilots and one live batch passed on it on December 29, 2026 ([evidence](docs/evidence/2026-12-29-phase-1b-live-batches.md)). [`luna-pilot-v1`](profiles/luna-pilot-v1.json) is `composer-pilot-v2` with the model `gpt-6-luna-medium` (GPT-6 Luna, medium effort) for both worker roles and the planner. The owner decided on December 29, 2026 that development runs name the cheapest model directly through Cursor instead of Auto, to control use of the third-party pool. Never change the profile inside a run or batch, and don't pool its results with those of another profile.

**Quota:** Luna draws on Cursor's third-party model pool. Before and after each Luna run, record both Cursor pools, `primary` and `secondary` under `usageByProvider.cursor` in `~/.pi/agent/provider-failover-state.json`, with its `fetchedAt`: `quota-snapshot` saves only one combined figure. There is no stop limit below 100%: the owner wants the third-party pool used up on Luna. For the order of models (Composer, Luna, Auto, Haiku) see [Model runs and dispatch](AGENTS.md#model-runs-and-dispatch).

The pinned CLI lists no bare `gpt-6-luna`; the other efforts and every `-fast` variant are refused.

```sh
bash infra/pilot-profile/v2/build-image.sh --luna gascity-factory-batch:luna-pilot-v1-candidate   # prints the image ID
infra/tests/pilot-profile-v2-auto-image.sh   # Auto and Luna contents, and the default build is still Composer
IMAGE=sha256:IMAGE_ID
python3 -m pip install --target /tmp/lane-b-deps -r infra/planner/requirements.txt
python3 infra/tests/catalog-batch/lane-b-batch --evidence /tmp/lane-b-evidence --image "$IMAGE" \
    --python-dependencies /tmp/lane-b-deps --profile luna-pilot-v1 installed-single installed-planted
```

The build takes the Auto city files and names Luna in them. The other checks, the install on fresh volumes and the warning against swapping images on existing volumes are as for the [Auto batch image](#auto-batch-image); compare `profile_sha256` with `shasum -a 256 profiles/luna-pilot-v1.json`. A city that a Composer or Auto image created is not migrated.

Live runs on December 29, 2026 showed that the account serves `gpt-6-luna-medium` to the workers, and that with `--print` the CLI reports it as `GPT-6 Luna 272K Medium`. The planner accepts that name, `GPT-6 Luna Medium` and the slug, and refuses anything else as `model_mismatch`. Still unproven: how the pool's exhaustion looks to `cursor-guard`.

### Run a batch

On a factory running the batch image, with an accepted plan from [Plan a batch](#plan-a-batch):

```sh
RUN=$(docker compose exec -T city pilot-run prepare --plan /dev/stdin < plan.json)
docker compose exec -T city pilot-run launch "$RUN" | tee "launch-$RUN.txt"   # keep this file on the host
docker compose exec -T city pilot-run wait "$RUN" --timeout 55m
docker compose exec -T city pilot-run report "$RUN"
docker compose exec -T city pilot-run verify "$RUN" > "approved-chain-$RUN.json"
```

Then compare the chain with the host's own records and with the pilot repository's current `main`, from the same directory. Do not publish unless this prints that they match:

```sh
jq -enr --arg run "$RUN" --arg plan "$(shasum -a 256 plan.json | cut -d ' ' -f 1)" \
    --arg main "$(docker compose exec -T city git -C /factory/pilot rev-parse --verify refs/heads/main)" \
    --slurpfile chain "approved-chain-$RUN.json" --argjson launch "$(tail -n 1 "launch-$RUN.txt")" '
    def bound: [.base, .plan_sha256, .config_sha256, .profile];
    if ($chain | length) == 1 and ($launch | bound | all(type == "string")) and $launch.run == $run
        and ($launch | has("replay") | not)
        and ($chain[0] | bound) == ($launch | bound) and $launch.plan_sha256 == $plan and $launch.main == $main
    then "The approved chain of \($run) matches the launch, plan.json and main"
    else error("DO NOT PUBLISH: the launch was a replay, or the approved chain, the launch snapshot, plan.json and main differ") end'
```

An approved chain does not name its run, and two runs of one plan can have chains that differ only in their commits. The run ID in the two file names is what ties a chain to its launch: use the names above, set `RUN` once, and never copy or rename these files.

Workers share a user with the controller and can write the whole run directory. One that rewrites the plan, the manifest and `dispatch.json` together passes every check inside the container, `verify` included. So does one that moves `main` and changes `dispatch.json` to agree. A [replay](#replay-one-implementation-step) of the last step holds a verdict for every stage, so one that also removes the replay from the ledger and recomputes its digests gets an ordinary approved chain from `verify`; the `replay` field of your launch snapshot still shows what was launched. Only this comparison, against files that never entered the container again, shows these.

- `prepare`, `launch`, `wait`, `review` and `verify` allow 15 seconds for each Gas City call that checks the formula layout and the profile, and `launch` also for each earlier workflow and the event cursor. `gc timed out` or "do not resolve to the protected pack" on a busy host can mean only that: check that `gc formula list --json` and `gc config show` answer, then repeat the command.
- `prepare` reruns the planner's preflight on base `2aff2b21b6a5fb9d9b192013db169ab83738b9b6`, in the [run mode](infra/planner/README.md#run-mode) that the bead judge uses, stores the plan and the Catalog spec read-only as `plan.json` and `spec.md`. It renders no context packs; [each launch does](#context-packs). It prepares nothing for a plan that fails preflight or names another base. A plan for the benchmark's program needs two more options: see [Run a stockroom task](#run-a-stockroom-task). If any earlier run launched the same plan, it refuses, whether that run passed, failed, was cancelled or was cut short: change the plan, or repeat it on purpose with `--trial 'REASON'`, which the manifest records. The reason cannot be blank. The message names the earlier runs. `prepare` does not read their ledgers, because a damaged or shortened ledger can hide attempts; use `report` to see how they were spent. The formula is chosen by bead count: 5 to 8 for Catalog, 1 to 6 for `stockroom`. A plan never adds or edits one.
- `launch` prints the launch snapshot: base, plan hash, bead order, the manifest's own hash, `main`, `config_sha256` and the profile identity. The copy you keep outside the container is the record for the comparison above. `launch` refuses if an earlier run's workflow is open or unreadable, or if its launch record names a workflow that Gas City does not say is that run's. It also refuses if the plan, its spec, the profile or the configuration no longer matches the manifest, or if another run has launched the plan since `prepare` and this one was prepared without `--trial`. It cannot tell whether the manifest itself was edited since `prepare`: the manifest's hash is first recorded at launch, and every later check compares with that. So read the printed snapshot, and compare its plan hash with your own copy of the plan.
- `wait` exits 0 on a pass, 1 when the workflow closed without one, 2 on a timeout and 3 when the run no longer matches its launch snapshot (manifest, plan, spec, `main`, profile, `config_sha256` or formula layout), its ledger is damaged, or Gas City does not answer for the workflow within 15 seconds. It checks the snapshot and the ledger only once the workflow has closed, so exit 2 says nothing about whether an open run is intact. Rerun it after a timeout; it is safe to repeat. Gas City 1.5.1 sends no close event for a workflow that failed, so `wait` also reads the workflow every 10 seconds and reports a failure within about 30. While it waits it says once when the worker route is held, and when a reservation is past its deadline with its guard frozen or gone. Follow [Guard recovery](#guard-recovery) or [Restart recovery](#restart-recovery).
- `report` lists every launched attempt from the ledger, with its launches, verdict and times, or `no verdict`. `status` adds the workflow's beads and, under a bead whose worker reported itself blocked, what it wrote.
- **The spec is checked wherever the plan is.** `launch`, each worker launch, the gate, `wait`, `verify`, `report` and `status` read `spec.md` once, as a regular file of at most 64 KiB, and compare it with the digest in the plan. The gate does so before it repeats a recorded verdict. If the file is missing, changed, a link or a FIFO, the gate holds with `infra:spec`, a worker launch ends in the guard's `prepare_failed` hold, and no attempt is spent. A run that an image without this check prepared has no `spec.md` and is refused the same way: an image never runs on another image's volumes.
- **A green pass counts only if every command was compared.** The judge says how far it got: `"commands": {"set": "catalog-v1", "compared": 248, "complete": true}`. The set must be the one for the run's program. `stockroom-v1` has 44 calls and a pass needs all of them; the number for Catalog varies. The ledger's verdict and each green entry in `verify-*.json` keep that field. The gate, every reader of the ledger and `verify` refuse a green pass without a complete comparison, as a fault that costs no attempt. Red verdicts have no `commands`. The approved chain that `verify` prints doesn't show the field.
- `wait`, `verify`, `report` and `status` read the ledger under the same rules as the gate. If the gate would refuse it, none of its verdicts count: `verify`, and `wait` once the workflow has closed, exit 3, and `report` and `status` print `DAMAGED` and exit 3. Preserve the run directory and find the cause; do not edit the ledger. An unfinished last line only means that its writer was killed: it does not count, `report` and `status` say so, and the gate removes it on its next read.
- A ledger that passes these rules can still be forged. The digest chain has no key, so a worker that rewrites the whole ledger can make one that holds, and `wait` then reports a pass. Only `verify`, which judges every commit again, is grounds to publish.
- `prepare --plan`, `prepare --from-test-commit` and every `launch` look at each directory under `/factory/pilot-runs` and refuse if one is damaged, whichever plan or task it ran and even with `--trial`, because it could be a launch of this plan that lost its record. The message names the run. This catches a record that was lost, cut short, or altered so that it no longer names its own run, its plan or task, and its manifest. Only `launch` also asks Gas City whether the recorded workflow is that run's own and closed. It does not catch a run whose launch records were all removed on purpose, or a removed directory. Only the launch snapshots you keep outside the container show those. **A damaged single-bead run therefore also blocks a batch** until you move it aside. A run directory is sound in one of two states:
  - Never launched: it holds exactly what `prepare` writes, so no `packs` directory, with a readable manifest, a `spec.md` for a batch and an empty ledger. The ledger of a [replay](#replay-one-implementation-step) holds the accepted stages it starts from, and nothing else. Without a manifest `prepare` was interrupted; that directory is ignored. Put no notes or other files in a run directory before its launch; if that is all that is wrong, remove them.
  - Launched: `dispatch.json` names this run, its plan or task, and the hash of the `manifest.json` that is there. Both must be complete regular files; a link or a FIFO is refused. Damage to its plan or ledger does not matter here.
- To get past a damaged run, move its directory out of `/factory/pilot-runs`, but only in this order:
  1. Confirm in Gas City that its workflow is closed: `docker compose exec -T -w /factory/city city gc bd list --all --limit 0 --metadata-field 'gc.var.run=RUN_ID' --json` must show exactly one `gc.kind=workflow` record, with status `closed`. `launch` finds earlier workflows only through the files in these directories, so moving one that is still open lets a second workflow start beside it. If it is open, or none or several match, leave the directory where it is.
  2. Preserve the evidence, then move the directory.
  3. Nothing will refuse a plan that only this run launched any more. Treat the next run of that plan as a deliberate repeat: `prepare --plan FILE --trial 'REASON'`, naming the moved run in the reason. Do not launch a run of the plan that was prepared without `--trial`.
- `verify` makes the same snapshot checks, runs the judging rules again on every accepted commit, writes the results to a new `verify-*.json` in the run directory without touching the ledger, and prints the [approved chain](infra/publisher/README.md) only if all pass. Exit 3 means no chain: do not publish.

`config_sha256` covers the launcher, the guard, `batch-stage`, both single-bead gates, every file of the judging module, the formulas (eleven, or seven in [older images](#batch-image-build-install-and-roll-back)), the prompts and the active profile. The plan varies per run, so its hash is recorded separately. A step that fails twice stops the batch for the owner (see the policy above); never prepare a new run to get a fresh budget.

### Context packs

Each worker gets a new context pack just before it starts, after its clean tree is made and before the launch is recorded. [`commit_packs.py`](infra/planner/README.md#packs-from-a-commit) renders it from the commit that the worker starts from, so an implementer sees the accepted test and the code that earlier beads really produced. The worker reads `packs/BEAD.ROLE.json` in the run directory.

- **A retry** also gets the name of the failed check and up to 4 KiB of the gate's output, inside the limit of 32 KiB. If there isn't room for everything, code excerpts go first and are named under `omitted`, as is code that the plan says to read and an earlier bead removed. Then the middle of the output goes. The check's name, the requirements and the criteria always stay.
- **The hash of the pack** is `pack_sha256` in that launch's ledger record. A copy named `packs/HASH.json` stays when a retry replaces the worker's file. `verify` copies the hash of every launch into its `verify-*.json` under `packs`. The gate, `verify` and `report` refuse a ledger with a launch that has no hash, which includes every run that an older image launched. Workers can write all of these files, so a hash shows what was launched only as far as you trust the ledger.
- **If no pack can be made**, the launch ends in the guard's `prepare_failed` hold, no worker starts and no attempt is spent. The run's `stage.log` gives the reason:
  - `infra:interface-drift`: the accepted code doesn't declare something that the bead consumes. The bead judge refuses such a commit, so expect this only if the two disagree. Clearing the hold can't help, because the next launch finds the same. Stop the run and take the reason back to the planner for a new plan. No worker failed.
  - `infra:pack`: the renderer refused, crashed or ran out of time, or the pack could not be written. "The bead is too big" also needs a new plan. For anything else, fix the cause and follow [Guard recovery](#guard-recovery).
- **Time.** The Go parser is compiled for each pack, because a worker could plant another program in the shared build cache. That took 3 to 7 seconds of the 30 that a launch has to prepare, and about 11 when it had one processor. The `launch` line in `stage.log` gives `seconds` in all, `before_tree` for the part that includes waiting for a claim, and `render`.

### From a stockroom spec to an open PR

Run on the host with the [planner dependencies](infra/planner/requirements.txt), a qualified image and login (Auto by default), and no other factory running. Use a trusted local stockroom repository and the full SHA of the real `main` commit, **not** the batch's parentless seed. The default `--target` is `mikkel250/gascity-stockroom-pilot`.

```sh
factory=infra/operator/factory-run
"$factory" new --spec "$spec" --repo "$repo" --base "$base"
# Or start at host lineage, using candidate.bundle, chain.json, plan.json and spec.md:
"$factory" new --candidate "$dir" --repo "$repo" --base "$base"
```

For a new run on the Claude subscription, add `--profile haiku-pilot-v1` to `new`. [Build and qualify the image](#haiku-batch-image-h4-offline-only) first. For GPT-6 Luna on ChatGPT Plus, add `--profile codex-pilot-v1 --account 1` or `2` and see [Codex logins](#codex-logins). Leave `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN` and `DOCKER_HOST` unset. The command uses the `gascity-factory-claude` Keychain item for planning, workers, review, fix planning and recheck. Before each of these steps a short Haiku call checks that paid overage is disabled. Paid overage ends the run. `factory-run` has no built-in reserve. See [pauses and limits](docs/RUN_THE_FACTORY.md#pauses-and-limits) for optional stop percentages, `tick` and the queue. `resume` keeps the recorded profile; older runs without one use `auto-pilot-v1`.

Choose where to stop after a clean review or one verified fix. Stockroom runs no held-out oracle. Complete the [publisher setup](infra/publisher/README.md#stockroom-publisher) before publishing.

- Neither flag: check locally and stop at **ready to publish**.
- `--publish`: open the PR and stop at **open_pr**. You can also use `infra/operator/factory-run resume ID --publish` after a local check.
- `--merge`: open the PR, merge it and fast-forward the bot fork. Only `mikkel250/gascity-stockroom-pilot` is approved. Use `infra/operator/factory-run resume ID --merge` from **ready to publish** or **open_pr**. On **merged**, `summary.url` and `summary.merge_commit` identify the PR and commit. Pull the new `main` before the next run.

For `checks_pending`, wait for the checks, then `resume ID`. After an hour it becomes `needs_person`, and `tick` stops retrying it. For `checks_not_passed`, fix the failure in a new run. On `base_drift`, start from the new `main`. For `pr_mismatch` or `merge_refused`, compare the PR with `publisher.json` and check GitHub's merge rules. After a lost reply, `resume ID` checks GitHub first. Only merge requests count toward the two-try limit. If both were sent and the PR is still open, inspect it before taking further action. If only `sync-fork` failed, `resume ID` retries just the sync.

Keep the printed ID. `~/.local/state/gascity/factory-runs/ID/run.json` lists each try and its evidence directory. After an interruption or `no_result` (provider, Docker or incomplete evidence), resolve the fault and run `infra/operator/factory-run resume ID`. It keeps the publication choice, contains the interrupted try and allows one new try. A restarted factory needs a new launch in a fresh project. Outside the merge step, two missing results need a person. A passed step or final failure is never retried. A confirmed provider limit pauses until reset (exit 75), without spending a try. After collection or a final stop, the command removes the project’s container and network but keeps both volumes.

| Stop | What to check before a new run |
|---|---|
| `unsupported_program`, `plan_blocked`, `plan_refused`, `prepare_refused` | Check the stockroom base and spec, answer the printed questions or inspect the rejected plan. |
| `factory_unhealthy`, `guard_held`, `batch_failed`, `batch_timeout` | Check the factory, login and billing, [guard](#guard-recovery), or the last attempt in `report.txt`. The same stops apply to a fix batch. |
| `changed`, `chain_mismatch`, invalid input, snapshot/export mismatch or [lineage refusal](infra/lineage/README.md) | The evidence changed, did not match or failed host checks. Recover the correct inputs; don't edit a try. |
| `review_failed`, `cannot_review`, `needs_person` | The review was unusable, a request lacks a working reproducer, the program did not build, or retries ran out. Inspect the reason and findings. |
| `fix_plan_failed`, `all_declined`, `returned_to_planner`, `recheck_failed` | No accepted fix plan, an outstanding request or repro gap, or no usable recheck. Inspect the fix plan and recheck; there is no second fix round. |
| `merged_unverified` | GitHub merged the PR, but its parents or tree didn't match. Don't start another run. Use `summary.url` and `summary.merge_commit` to open a revert PR, notify the owner and record an escape. |
| `secret_found`, `base_drift`, `target_not_configured`, other publisher refusals | Remove the secret, check both `main` refs and target setup, or reconcile the branch and PR using `publisher.json`. |

### Run a stockroom task

**Run live once, on D1 ([evidence](docs/evidence/2026-12-31-first-live-stockroom-run.md)).** `stockroom` is the [benchmark's program](benchmark/README.md). Its plan brings its own spec, and its base commit comes in a Git bundle, because the pilot repository holds only Catalog. Use fresh volumes. [`benchmark-run approve`](docs/plans/frontier/stockroom-dispatch.md#51-needed-for-d1) (unit S6) makes the bundle and keeps the host's record of what was approved. Nothing here replaces that record: workers can write everything in the container.

**Upload only while no worker is running, and only to volumes that hold no other seed.** Workers share a user with `prepare`, so they can read an upload before `prepare` can refuse it, and two seeds can be one program with and without a planted fault. If another task's seed ever entered a container whose volume already held one, discard that volume and its runs, even if `prepare` refused the seed.

Set `PROJECT` to the new factory's Compose project. Without `-p`, these commands go to the [current factory](FACTORY_SETUP.md#current-factory). Run no other pilot in these volumes first, not even `help`: `benchmark-run` then refuses them for good.

The spec and the bundle must be regular files in the container. A pipe such as `/dev/stdin` is refused for these two. Copy them into a new directory named `.seed-*` beside the runs:

```sh
RUN=$(
    set -e
    UPLOAD=$(docker compose -p "$PROJECT" exec -T city sh -c 'mkdir -p /factory/pilot-runs && mktemp -d /factory/pilot-runs/.seed-XXXXXXXX')
    trap 'docker compose -p "$PROJECT" exec -T city rm -rf -- "$UPLOAD"' EXIT
    trap 'exit 130' INT TERM HUP
    for FILE in plan.json spec.md seed.bundle; do
        docker compose -p "$PROJECT" exec -T city sh -c 'cat > "$1"' _ "$UPLOAD/$FILE" < "$FILE"
    done
    docker compose -p "$PROJECT" exec -T city pilot-run prepare --plan "$UPLOAD/plan.json" --spec "$UPLOAD/spec.md" --seed "$UPLOAD/seed.bundle"
)
```

`prepare` removes every `.seed-*` directory when it ends, whether it prepared the run or refused it. The first trap covers an upload that never got that far. A killed `prepare` can leave one, with the program's source in it; the next `prepare` with a seed removes it first, or prepares nothing. `launch` refuses any run while one is there. Files uploaded anywhere else, such as `/tmp`, are not removed. Prepare one seed at a time: a second `prepare` refuses at once.

`launch`, `wait`, `report` and `verify` are the same as [for a batch](#run-a-batch). `--trial 'REASON'` goes last, if at all, and `--spec` and `--seed` only go together.

- **The bundle** is a version 2 Git bundle of at most 8 MiB with one ref and no prerequisite. Its commit must have no parent and be the plan's `base_commit`. It may hold no object that the commit doesn't reach, and must pass `git fsck --strict`. The commit may hold no link, submodule, unsafe path or agent configuration file.
- **The plan** must pass preflight in run mode for this spec, and the base's `go.mod` must be `stockroom`'s. The spec may not mention Catalog. Any other program is refused, and so is a Catalog plan with a seed.
- **The bead judge must take the commit as a base.** `prepare` asks the judge itself. It refuses, for example, an executable file, an empty file or one over 64 KiB, a Go file that isn't plain ASCII or isn't formatted, and a byte order mark. This takes a few seconds.
- **All of that is checked in a private temporary repository.** A seed that is refused there changes nothing in `/factory/pilot`. The objects are added last, just before the run appears. No ref is made or moved, `main` included.
- **A volume belongs to one seed, for good.** Before the import, `prepare` writes the seed's commit to `/factory/pilot-runs/seed.claim`. From then on it refuses every other seed, and `launch` starts a `stockroom` run only if the claim names its base. Two tasks can start from one program with and without a planted fault, so the second seed would show the fix. If `prepare` is killed, or runs out of disk or time, repeat it with the same seed: whatever it left belongs to that seed. For another seed use fresh volumes; never edit or remove the claim. `prepare` also refuses if `/factory/pilot` holds any other commit without a parent whose `go.mod` is `stockroom`'s, whether or not a ref reaches it. Tasks with the same seed can share a volume as far as `pilot-run` is concerned. Catalog runs don't need the claim or change it.
- A `stockroom` run can't be [replayed](#replay-one-implementation-step).

The offline tests are `python3 -B -m unittest infra/tests/test_pilot_batch.py` and `infra/tests/pilot-run-v2-seed.sh IMAGE`. The whole path, from the approval to the oracle, is rehearsed without a model on D1, D7 and D8. Run it on an image before its first benchmark run ([cases](infra/tests/catalog-batch/README.md#a-stockroom-task-from-its-approval-to-the-oracle)), with a Python that has `infra/planner/requirements.txt` installed:

```sh
python3 infra/tests/catalog-batch/lane-b-batch --evidence /tmp/lane-b-evidence --image "$IMAGE" \
    --python-dependencies /tmp/lane-b-deps --profile auto-pilot-v1 installed-stockroom-pass installed-stockroom-red \
    installed-stockroom-green installed-stockroom-blocked installed-stockroom-d7 installed-stockroom-d8
```

### Replay one implementation step

**Built and rehearsed offline with the batch image; never run live.** To run one bead's green step again from tests a batch already accepted, name the accepted test commit by its full ID. `report` on the batch shows it on the bead's passing red line. Type the batch's run ID, the bead and that commit yourself, note them on the host, and keep the batch's `plan.json` in the current directory: they are what you check the result against.

```sh
SOURCE_RUN=BATCH_RUN_ID BEAD=BEAD_ID TEST_COMMIT=FULL_COMMIT_ID
RUN=$(docker compose exec -T city pilot-run prepare --from-test-commit "$TEST_COMMIT" --trial 'REASON')
docker compose exec -T city pilot-run launch "$RUN" | tee "launch-$RUN.txt"   # keep this file on the host
docker compose exec -T city pilot-run wait "$RUN" --timeout 55m
docker compose exec -T city pilot-run report "$RUN"
docker compose exec -T city pilot-run verify "$RUN" > "replay-$RUN.json"
```

Workers can write the run directory here too. One from another run can swap the prepared replay's test commit or plan before the launch, and the launch snapshot, `verify` and the result then all agree on the substitute. So compare the result with what you typed and your `plan.json`, as well as with the launch snapshot, before you rely on it:

```sh
jq -enr --arg run "$RUN" --arg source "$SOURCE_RUN" --arg bead "$BEAD" --arg commit "$TEST_COMMIT" \
    --arg plan "$(shasum -a 256 plan.json | cut -d ' ' -f 1)" \
    --slurpfile result "replay-$RUN.json" --argjson launch "$(tail -n 1 "launch-$RUN.txt")" '
    def bound: [.run, .base, .plan_sha256, .config_sha256, .profile];
    def replayed: [.source_run, .bead, .test_commit];
    ($result[0] + {}) as $r | ($launch.replay + {}) as $from | [$source, $bead, $commit] as $typed |
    if $r.kind == "replay" and ($launch | bound | all(type == "string")) and ($r | bound) == ($launch | bound)
        and $launch.run == $run and $launch.plan_sha256 == $plan
        and ($r | replayed) == $typed and ($from | replayed) == $typed
    then "The replay result matches the launch"
    else error("DO NOT USE: the replay result differs from the launch snapshot, plan.json or what you typed") end'
```

- Only a Catalog run can be replayed. `prepare` refuses a test commit that a run with another spec accepted.
- `prepare` takes nothing but the commit. The run, bead and plan are those of the one run whose own ledger has a passing red verdict for it; the manifest names them under `replay`, and `launch` binds them in the snapshot. It prepares nothing for any other commit: an implementation commit, tests that failed the red check, an abbreviated ID, or tests whose run no longer has an accepted commit for every earlier stage. It reads every launched batch run, ledger included, to find the one source. So a damaged run directory, or a damaged ledger in any batch run, stops it until that directory is moved aside, in the order given under [Run a batch](#run-a-batch). If the source run itself is moved aside, its tests cannot be replayed.
- Before it prepares anything it reruns the judging rules of this image on the test commit and on every accepted commit before it, so tests the current rules would refuse are refused here too. This takes about as long as `verify` on those stages. `the judge could not decide, rerun prepare` means that the judge timed out, could not start or gave no verdict, not that the tests were refused.
- The plan is the earlier run's stored plan, read once: the copy the commits were judged against becomes the new run's plan. `prepare` reruns preflight on it. The worker's pack is [rendered at launch](#context-packs), from the test commit, as in a batch. It leaves out the earlier run's failed attempts, but nothing stops the worker from reading them: that run's `batch/RUN/BEAD/green/*` branches and its run directory stay in the shared volume. So does an accepted implementation, so don't use a replay to compare workers on a bead that already passed: copying that commit would pass the gate.
- The earlier run launched the plan, so a replay always repeats it: `--trial 'REASON'` is required, and the reason cannot be blank. `launch` requires it again, also when the earlier run has since been moved aside. Once launched, the replay counts as a launch of the plan like any other, whether it passes or fails, and the next run of the plan needs a reason too. A prepared replay blocks no other run. Before its launch its ledger must hold exactly the accepted stages it starts from; with anything more or less, the directory counts as damaged. The [failure policy](#phase-1b-batch-dispatch) still applies: a step that failed twice stops for the owner, and a replay is not a way around that. Use it when the owner asks for the trial, or to compare workers on the same tests of a bead that has not passed.
- The step is the batch's own green step: the same worker role and prompt, two attempts, the same guard and the same gate, which starts the tree at the test commit and judges the commit against those tests and the plan. The new run's ledger starts with a launch, judging and verdict record for each stage the earlier run accepted up to the test commit, which is where the gate reads what the step builds on. Each names the earlier run under `source`, and no approved chain can contain such a record, even if the manifest no longer says that the run is a replay. A worker can rewrite those records too, so the [batch comparison](#run-a-batch) refuses any launch snapshot with a replay. The earlier run and its commits are not changed.
- The replay formula (`catalog-replay`) is generated from the batch formulas' green step and is covered by `config_sha256`. The profile's `formulas` table does not list it, because it has no limits of its own: the validator names it and requires the batch's attempts and gate timeout, so allowing it changes no profile and no `profile_sha256`. Images that have `catalog-batch-1` to `-4` handle them the same way. The validator refuses any other formula file in the image.
- `wait`, `status` and `report` work as for a batch. `verify` reruns the judging rules on the one accepted commit and prints a replay result: the run, the source run, the bead, the test commit and the accepted commit. **It is not an approved chain and cannot be published**: the publisher accepts only a whole batch. Exit 3 means no result.

The offline tests are `python3 -B -m unittest infra/tests/test_pilot_replay.py`, `infra/tests/pilot-run-v2-replay.sh IMAGE` and the `installed-replay` case of the [batch rehearsal](infra/tests/catalog-batch/README.md#the-built-image).

### Guard recovery

A batch holds when a worker overruns its 30-minute wall time, the worker CLI exits with an error, a gate cannot reach a verdict after its retries, or the same attempt is relaunched a third time. No attempt is spent. `pilot-run wait` names the incident.

Gas City also stops a worker whose terminal shows nothing new for about three minutes while it holds a bead, and relaunches the same attempt on a clean tree. The event log then has `execution.step_stalled`, and each such relaunch counts toward that limit.

1. In `/factory/city`, run `/opt/factory/pilot-workflow/cursor-guard status` and read each marker. Preserve the evidence listed under [Worker-only guard](#worker-only-guard-stop-recover-or-roll-back), plus the run's `ledger.jsonl` and `stage.log`. Find and fix the cause first; on a provider or quota error, do not switch models.
2. If any marker is an `inflight` reservation, or a guard incident without `reaped_all: true`, do [Restart recovery](#restart-recovery) first. A gate hold (`class: gate_infrastructure`) or an incident with `reaped_all: true` needs no restart.
3. Run `/opt/factory/pilot-workflow/cursor-guard clear EXACT_INCIDENT_ID --reason 'specific reason'` for each marker, and check that `status` reports `clear`.
4. Run `gc resume --json`, then `gc reload --json`. Do not skip the reload: `gc resume` does not wake the controller, which can go on using the empty work list it cached while suspended for up to about six minutes ([evidence](docs/evidence/2026-12-27-guard-refusal-recovery.md)).
5. Run `pilot-run wait` on the **original** run again. The same attempt relaunches on a clean tree; after a gate hold, the commit already submitted is judged with no new worker. If nothing is claimed, wait at least six minutes before treating it as a fault.

### Stalled second attempt

A worker that sets `gc.outcome=fail` on its first attempt, against its instructions, normally frees the seat within seconds. If it finishes before Gas City has recorded its session's start, up to about 25 seconds after launch, Gas City can lose its sign-off and leave the session in the only seat, so attempt 2 cannot start ([cause](infra/tests/catalog-batch/README.md#what-the-rehearsal-showed-about-gas-city-151)). No real worker has done this yet.

- **Recognise it:** `pilot-run status "$RUN"` shows a step's first attempt closed with `fail` and another bead of that title still open. `pilot-run report "$RUN"` shows attempt 1 with `no verdict` and no attempt 2. `/opt/factory/pilot-workflow/cursor-guard status` still shows an `inflight` marker whose `at` is when attempt 1 launched.
- **What happens by itself:** Gas City nudges the old session after a few minutes. If the worker obeys, it claims attempt 2 without a launch record, and the gate should then hold with `infra:ledger`. Otherwise the guard stops it at its wall time, at most 30 minutes after it started, and holds with `worker_wall_time_exceeded`. Attempt 2 is not spent.
- **What to do:** if attempt 1's bead has been closed for a minute, attempt 2's bead is unclaimed and nothing is held, repeat the sign-off. In `/factory/city`, find the old worker's session ID with `gc session list` and run `gc runtime drain-ack SESSION_ID`. Attempt 2 should launch within about 15 seconds: it did in both rehearsed stalls. Never do this to a session whose bead is open. If attempt 2 is already claimed, or this doesn't free the seat, wait for the hold, then follow [Guard recovery](#guard-recovery). After a wall-time hold, its `clear`, then the resume, let attempt 2 launch from a clean tree.

### Restart recovery

Restart the container when `pilot-run wait` reports an overdue reservation (the guard is frozen or was killed, so nothing bounds its worker), when a hold has `reaped_all: false`, or when an `inflight` marker remains with no guard behind it. A restart is the only proof that no worker process survives.

1. In `/factory/city`, run `gc suspend --json` and verify `.city.suspended == true` in `.gc/runtime/suspension-state.json`.
2. Record `/opt/factory/pilot-workflow/cursor-guard status`, then run `docker compose restart city` and wait for the city to answer. Check that the suspension held and that the marker's `incarnation` is no longer the container's; for an `inflight` reservation, `status` then shows `overdue: true`.
3. Continue with steps 3 to 5 of [Guard recovery](#guard-recovery). `clear` is refused before the restart and accepted after it.

A commit submitted before the restart is still judged. An interrupted gate is rerun by Gas City and replays or judges from the ledger. The interrupted attempt is not spent and gets a clean tree. These paths are rehearsed offline by the `restarts`, `overrun`, `guard-killed` and `two-holds` cases of the [batch rehearsal](infra/tests/catalog-batch/README.md#lane-b-batch-rehearsal-prepare-and-gate).

### Gate canaries

Before each batch, run the canaries against the image ID in the [current factory record](FACTORY_SETUP.md#current-factory). They use synthetic inputs in disposable containers, without a model or factory volumes. On a busy ten-core host, an image without batch gates took five to nine minutes and a batch image (one with `check-batch`) about 20:

```sh
infra/tests/gate-canaries sha256:IMAGE_ID
```

Each run writes a JSON receipt with the image ID, the gate hashes and every case's result, and prints its path (under `~/.local/state/gascity/gate-canaries/`; a second argument picks another file). Keep it with the install or batch record. A commit or any change to a tracked or untracked file in the checkout during the run fails it, including another edit to a file that was already changed, because the receipt could not say what was tested. Don't redirect the output into the checkout. Cases marked `[smoke test only]` are open cases of the old single-bead gate, so a `whitespace`, `help` or `quiet` run shows that the installation works and nothing about quality.

On a batch image, `batch-matches-checkout` fails unless the image holds this checkout's bead judge, planner, batch programs and formulas. Run the canaries from the commit that built the image, or rebuild it.

This needs the pinned Go and Gitleaks images locally, and a Python environment with [`infra/planner/requirements.txt`](infra/planner/requirements.txt) installed. Don't dispatch unless it exits 0. Exit 0 means every case behaved as recorded, including the `open` ones, which are known false passes that no gate catches yet. See the [open cases and gaps](docs/evidence/2026-12-23-gate-canaries.md). If a gate fix makes an open case fail, move that case to closed in the fix's PR.

The disposable run exercises the `pilot-run` helper baked into the image. Completion coverage uses that copy; it does not read the running city's writable layer. An [operator-only helper replacement](#operator-only-helper-rollout-and-rollback) can change live bytes without changing the image ID. Before dispatch on the live factory, check both:

1. `docker inspect --format '{{.Image}}' "$(docker compose ps -q city)"` equals the image ID you ran the canaries on.
2. `docker compose exec -T city sha256sum FILE` matches the hash the canary run printed just before its results, for every gate file it lists. On a batch image the list ends with the files under `/opt/factory` that the batch gates run (`batch-stage`, `pilot-batch`, the judge, the planner and the formulas); compare those too.

Repeat this check after any helper install, rollback, or container recreate. A prior exit 0 does not cover a newly installed helper. If the hashes differ, rerunning the canaries on the same image can't clear it: don't dispatch a batch until you restore the matching helper or replace the city with an image that contains the new one and passes the canaries.

After changing the canaries, run their self-test: `GATE_CANARIES_IMAGE=sha256:IMAGE_ID python3 -B infra/tests/test_gate_canaries.py`.

## What the city does

1. The test author commits only `main_test.go` in the `tests` worktree. The source red check requires the committed baseline file to be an exact byte prefix, rejects additional paths, and expects exactly the named flat test (no subtests) to fail with the selected task’s marker. A passing test, build error, or unrelated test failure is not a valid red result.
2. The red check fast-forwards the separate `implementation` worktree to the accepted test commit. Only then can the implementer claim its bead. The implementer commits a `main.go`-only change on top of that exact test commit.
3. The green check tests a clean export of the commit, builds the CLI, and runs an independent set of inputs and exit-code checks. It rejects edits to the accepted tests, any other committed path, and unexpected worktree changes. A failed gate does not generate another model attempt or advance to review.

The formula supplies the selected task’s instructions. The [checks](infra/pilot-workflow/check) live outside the pilot repo, and review is against the checked commit, not whatever later happens to be in the worktree. These are engineering checks for a trusted, disposable pilot; the roles and controller share a container user, so this is not an OS-level trust boundary for hostile code or agents.

## Inspect or stop

Each run’s worktrees, `manifest.json`, `dispatch.json`, and `artifacts/` live under `/factory/pilot-runs/RUN_ID` inside Docker. The manifest records the base commit, profile, config checksum, requested model, tool versions, and skill revision. Gas City records workflow and attempt status. Actual model served and billed usage are not inferred from the configured slug. Check the Cursor dashboard separately for allowance.

To inspect an **existing** run safely, use its recorded ID with `status`, `wait RUN_ID --timeout 10s` and, after pass, `review` as above. For a batch run use `verify` and the comparison under [Run a batch](#run-a-batch) instead; `review` refuses it. An already-completed run settles from authoritative state and its green evidence or ledger without watching. These observation commands do not prepare, dispatch or cancel work; do not run `prepare` or `launch` just to inspect it.

If a gate fails, `status` shows the outcome, with the reason of a worker that set `factory.blocked`, and the worktrees are retained for diagnosis. A new run starts from `main`, not from a failed branch. For a comparison, pass the recorded base SHA to `pilot-run prepare` and compare the manifest’s config checksum too. A fresh volume creates its own rig-registration commit; its `main` is not necessarily the recorded base, even with the same Go source.

### Cursor effort before a profile change

Gas City workers use the container’s `cursor-agent`, not the host’s Pi extension. The [Composer baseline profile](profiles/composer-pilot-v1.json) requests `composer-2.5` without an effort suffix, [`luna-pilot-v1`](profiles/luna-pilot-v1.json) requests `gpt-6-luna-medium`, which carries its effort, and the current factory's [`auto-pilot-v1`](profiles/auto-pilot-v1.json) requests `auto`, which names no model or effort. None needs a change.

For comparison, Pi 1.10.0 reported these **host** mappings for its `cursor` provider:

| Model | Pi `minimal` requests | Pi `xhigh` requests |
| --- | --- | --- |
| GPT-6.2 Sol and GPT-6.3 Astra | `low` | `max` |
| GPT-6 Luna | `none` | `max` |

`/adaptive status` shows the current host mapping. The extension blocks Max aliases on adaptive routes only. It does not guard factory dispatch or establish that a CLI `-xhigh` slug means Max.

Before proposing a different Cursor worker, check the installed container CLI version and its model roster for the intended account. Record the exact slug, evidence for the requested effort, and the applicable pool and pricing. If effort or cost is unclear, stop before dispatch. Keep premium acceleration disabled and get owner approval for any profile change. Record served effort and billing as unknown unless independently verified.

### Cursor model attribution (offline)

After independently verifying a completed pass, use a private copy of `run-<ID>` containing `manifest.json`, `dispatch.json`, and `artifacts/{red,green}.json`. Preserve the original gate file modification times. Use a standalone SQLite backup of Cursor’s `ai-code-tracking.db`, not a copy of just the main database from an active WAL database. The backup can contain tracked file contents; keep it out of Git and PR artifacts.

```sh
python3 -I infra/pilot-telemetry/model-attribution.py \
  --run-dir /path/to/copy/RUN_ID \
  --tracking-db /path/to/backup/ai-code-tracking.db
```

Replace `RUN_ID` with the actual `run-…` directory name. On success, save stdout as `model-attribution.json` beside the copied manifest if you need to retain the report. It includes conversation IDs, so keep it with private run evidence. The tool does not modify its inputs, contact Gas City, or run Cursor. It does not verify a workflow result, even for legacy runs with passing gate artifacts.

`worktree_window_only` describes the evidence: edits in `tests/` from prepare through red, and in `implementation/` from red through green. These are not worker session boundaries. For example, a CLI edit after prepare but before launch can appear in the `tests/` window. With native-cook dispatches, both gate bead IDs must match their iteration IDs in the dispatch. Legacy dispatches without that mapping are labeled `legacy_unverified`.

`cli_tracked` means the matching edits agree on one CLI model label and one conversation that is not shared with another worktree. `no_evidence`, `incomplete`, and `ambiguous` leave the model label unset rather than substituting the requested slug. Rejected inputs exit `2` without a report. Edit telemetry cannot cover read-only calls, prove a server-served model, or measure token use or billed usage.

Test the helper without Docker or a model: `python3 -B infra/tests/test_model_attribution.py`.

### Record and compare batch evidence

Before a measured batch, check that the host and factory use the same Cursor account and leave other Cursor work idle. Use `batch.py quota-snapshot` with a new private filename before dispatch and again after usage settles. The command refuses unless pay-as-you-go is disabled and saves no account identifiers.

Assemble each run's [batch manifest](infra/pilot-telemetry/README.md) from the accepted plan, workflow result, ledger, snapshots and oracle verdict. Run `python3 -I infra/pilot-telemetry/batch.py validate BATCH.json`, then `python3 -I infra/pilot-telemetry/batch.py compare RUN_A.json RUN_B.json`. Comparison is offline and requires the same plan and base. Quota deltas are account-level estimates, not measured usage by a bead or model.

### Stop or abandon a run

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

The historical unguarded quota probe saw two `composer-2.5` invocations about 31 seconds apart with the workflow pending. It did not establish the real CLI's error format or account exhaustion behavior; formula `max_attempts = 1` is not a provider-start retry cap. The [original slung-root recovery failures](docs/evidence/2026-12-07-cursor-guard/README.md) and [native cook controls](docs/evidence/2026-12-07-guard-diagnosis/README.md) are separate checkpoints. `bash infra/tests/rehearse-cursor-guard.sh quota entrypoint restart cook` reproduces passing recovery of an original **cook-created** workflow; the default `quota` control still uses sling. Both are network-disabled disposable tests, never live recovery commands. Unit checks: `bash infra/tests/cursor-guard-unit.sh` and `bash infra/tests/native-cook-unit.sh`. The installed launcher uses native cook for future launches; none was dispatched during installation. Do not clear markers, change root status, resling, or copy the diagnostic PATH override into the live city.

If a **real** provider/quota failure occurs, do not relaunch, tier up or switch providers; preserve evidence and use the existing container pause command (`docker compose stop`, without deleting volumes) if dispatch must be stopped. Resume only after diagnosing the failure and checking the approved route/allowance.

<a id="worker-only-guard-stop-recover-or-roll-back-candidate-not-installed"></a>

## Worker-only guard: stop, recover, or roll back

This procedure is for the **GC provider command** layout, not a global `cursor-agent` replacement. `cursor-agent status/login/models` are operator commands; `/opt/factory/pilot-workflow/cursor-guard status` reports the guard. The passing offline paths and the two misleading stop signals are in the [worker-guard evidence](docs/evidence/2026-12-07-worker-guard/README.md). None of the following authorizes a live change.

**Stop and verify.** Freeze all operator launches and resumes. If the [restart job](#automatic-restart-after-a-rate-limit) is loaded, pause it first with `touch ~/.local/state/gascity/restart-after-rate-limit/pause`, or unload it: a guard hold and `gc suspend` look the same to it, and it would resume the city after the reset. Record the Compose project, container ID/start, mounts, current session IDs/workflow roots, and `pilot-run status RUN`. In the target city's `/factory/city`, run `gc suspend --json` and verify `.city.suspended == true` in `.gc/runtime/suspension-state.json`. This prevents new starts; it is **not** a kill switch for a running CLI. Use `gc session list --state all --json` to identify each active/creating/draining model session; run `gc session suspend EXACT_SESSION_ID --json`. Do not wake sleeping sessions to test the stop. Check the recorded runtime PIDs **and their descendants** (PID plus process start ticks, not PID alone); inspect the process table for any remaining Cursor/guard runtime. Do not log argument lists containing prompts or credentials. In the rehearsal all four identities had to stop executing within 60s and the session subsequently had to settle to asleep/suspended. A reply saying `suspended`, an empty tmux list, and TERM to the wrapper alone are not proof. If any CLI cannot be accounted for, times out, or another start occurs, stay stopped: no clear, rollback, or resume. If needed, use the existing container-stop procedure without deleting volumes. Treat a later restart as a separate operational decision.

**Before replacing the Bash guard image**, clear any old holds with the old guard after the checks above. Old incidents have no container incarnation. The Python guard cannot prove containment for them, even after restart. If an old hold remains after replacement, stay suspended and follow the manual repair procedure below.

**Choose recovery by state**, under `/factory/city/.gc/runtime/cursor-guard/`:

- **Python guard:** `/opt/factory/pilot-workflow/cursor-guard status` lists each marker and its ID. For an abandoned `inflight` reservation or a guard incident without `reaped_all: true`, restart the suspended container first and verify that the container incarnation changed and the city is still suspended. An overdue reservation or free seat lock alone is not proof. For a gate hold or a completed guard incident with `reaped_all: true`, no restart is needed. After reconciling the work as below, use `clear` separately for each ID (including an incident retained in `inflight` beside a gate hold). Verify that no markers remain before resuming.

- **Worker past its time limit:** the guard publishes the hold, then goes on killing the worker's processes for up to 8 seconds. If any are left after that, or if Gas City stops the guard first, the hold keeps `reaped_all: false` and needs the container restart above.

- **Complete incident:** preserve the incident, `last-cli`, native-suspend log, run manifest/dispatch, gate results and worktree state. Verify the original workflow ID, claimed leaf and whether it already committed; check the provider condition and allowance without a paid probe. With work reconciled and authority to recover, `/opt/factory/pilot-workflow/cursor-guard clear EXACT_INCIDENT_ID --reason 'specific reason'` (use the absolute guard path above) archives the incident under `history/`. Verify history and native suspension. Clearing the incident does not release session holds. Before resuming, use `gc session list --state all --json` and the recorded workflow/leaf to identify any held sessions needed for recovery; verify unrelated smoke sessions remain suspended. If a required held session cannot be identified unambiguously, stay paused rather than waking by role or alias. Once the incident is reconciled, run `gc resume --json`, then `gc reload --json`. Do not skip the reload: `gc resume` does not wake the controller, which can go on using the empty work list it cached while suspended for up to about six minutes ([evidence](docs/evidence/2026-12-27-guard-refusal-recovery.md)). City resume does not clear individual holds: recheck session state, then run `gc session wake EXACT_SESSION_ID --json` only for required sessions that are still held. Leave unrelated sessions suspended. Observe the **original** run with a bounded wait. Never re-sling to get around a hold. An isolated child HUP or literal exit 129 holds. The Python guard treats a child killed by HUP within 250 ms of its own HUP as a pane stop, not proof of child success.
- **Manual repair — legacy `inflight/` or incomplete evidence:** could be an active CLI or a crash before its result was recorded. Stop as above. An empty marker, an available lock, and the absence of `incident.json` are not proof of failure or success. Do not use `clear`, manufacture an incident, or delete the marker. Preserve the entire guard state and work evidence with restricted permissions. If there is unaccounted-for work, ambiguous spend, or a live descendant, leave the latch in place. Manual repair requires an explicit operator decision. In an exclusive maintenance window, hold the launcher's `launch.lock` and the guard's existing `lock` with nonblocking `flock` (never unlink a lock); recheck native suspension, stopped runtimes and unchanged state **under the locks**. Archive the original marker by same-filesystem rename to a unique, never-overwritten history directory together with `last-cli` and a record of the evidence, operator, reason, and unresolved outcome. If verification or archival fails, retain the deny state and stop. Verify the archive and that native suspension remains set before releasing the locks. Do not resume as part of repair. This exceptional manual repair has not been rehearsed on production.

**Historical paired recreation or rollback (retired factory only):** Follow the [exact image-pair procedure](docs/evidence/2026-12-08-worker-guard-package/exact-rollout.md). Do not swap in the source-built opt-in target: it changes the gate and baked template. Do not roll back to the prior live image alone: its baked launcher differs from the actual installed preimage. Use the two pinned images and the paired Compose override; stop, verify suspension, save the stock config preimage (reuse the saved stock backup if already guarded), pair and verify the config while stopped, then use **create → inspect → start**. Preserve both volumes and incident history. Verify the full provider route, health, existing completed run and absence of new worker starts while suspended. Never bypass pending work or an unresolved guard incident by restoring the unguarded launcher.

## Automatic restart after a rate limit

**Draft, not installed.** `infra/operator/restart-after-rate-limit.py` implements [Part 4 of the Haiku contingency plan](docs/plans/2026-12-25-haiku-contingency.md#part-4-automatic-restart-after-a-rate-limit). It has been tested only offline (`python3 -B infra/tests/test_restart_after_rate_limit.py`): the tests run the guard's own `status` and `clear` code over a temporary directory, with a fake `docker`, fake `gc` and fake quota sources. Do not load it against the live factory until it is qualified against the real guard and a clean restart of an interrupted task (Lane B slice 2). Until then every hold follows the manual recovery above.

Each run makes one pass and exits. It reaches the factory only through `cursor-guard status`, `cursor-guard clear`, `gc resume --json` and `gc reload --json`, by `docker compose exec` in the Compose project of the worktree it runs from. While the guard reports no stop it runs `status` and nothing else. When a hold first appears it reads the provider's quota once: `cursor-agent usage --json` for `--provider cursor`, or one small Haiku call for `--provider claude`. It reads quota only while the operator's same-account record (below) is in place. It clears the hold and resumes the city only if the hold was first seen within 15 minutes of the stop, that reading showed an exhausted window, the provider's reset time plus one minute has passed, a second reading from the same provider shows quota available, and the task has had fewer than two automatic resumes. It never changes the profile or model. After a successful resume it runs `gc reload` once, because ready work can otherwise stay unclaimed for up to about six minutes ([evidence](docs/evidence/2026-12-27-guard-refusal-recovery.md)). If that reload fails, the script logs it and repeats nothing: the resume stands and work starts late. Run `gc reload --json` in `/factory/city` to end the wait early.

Everything else stays held and goes to the owner, once per incident: a stop the quota data does not confirm, including a time overrun; missing or unreadable quota data, including any quota window whose reset time is already past; a first look at a stop that ended before its verdict was saved; a missing, invalid or changed same-account record; a hold of any other class; an abandoned `inflight` reservation; more than one marker or incomplete evidence; unproven containment; a hold first seen more than 15 minutes after the stop, for example one the Mac slept through; a reset more than six hours away; a resume that was interrupted or failed; a task at its cap; a hold that is back after the script finished with it, as after a snapshot restore; and, on Claude, weekly usage at 85% or more. Recover those by hand as above. A handover is final: the script does not resume that hold later, even after the reset. A failed or interrupted resume still counts toward the cap and is not retried. One case waits instead: a hold the guard recorded less than a minute ago with `reaped_all: false` is left to the next pass, because the guard may still be stopping its workers.

If `cursor-guard status` gives no usable answer, the script clears and resumes nothing and exits 1. It still delivers notices it had saved, hands an interrupted resume to the owner, and after 15 minutes without an answer tells the owner once. Stopping the container on purpose produces that notice too.

- **State:** `~/.local/state/gascity/restart-after-rate-limit/` (`--state-dir`). `state.json` holds each incident's cause, reset time and stage, and the resume count per task. Owner notices are files under `notifications/`, plus a log line containing `OWNER ACTION NEEDED`.
- **Counts:** the script never lowers a count. Never edit `resume_counts`: lowering one lets a task pass the cap of two. A task at its cap is recovered by hand, like any other hold. Today's guard names no task, so every stop draws on the single `unidentified-task` budget: after two automatic resumes in total, every later stop goes to the owner until the guard records a task ID. If `state.json` is unreadable the script does nothing and exits 1; repair or restore the file, and do not delete it to get past the cap.
- **Same account:** both quota commands report the account this Mac is signed in to. The factory signs in separately (the Cursor login in `city-home`; for Claude, the token passed to the container), and the script cannot see which account that is. Before loading the job, and again after any change to the host login, the factory login or the factory itself, compare the two: `cursor-agent whoami` on the host against `docker compose exec city cursor-agent status`, or for Claude the account that issued the factory's token against the host's `claude` login. Only if they are the same account, record the check: `date -u +%Y-%m-%dT%H:%M:%SZ > ~/.local/state/gascity/restart-after-rate-limit/same-account-cursor` (or `same-account-claude`). Without a valid record for its `--provider` the script reads no quota and hands every stop to the owner. If the accounts differ or you cannot tell, delete the record. A hold confirmed under one record goes to the owner if that record is removed or rewritten before the resume, so do not rewrite it while a hold is waiting unless a login did change.
- **Pause:** while `~/.local/state/gascity/restart-after-rate-limit/pause` exists the script clears and resumes nothing and makes no quota call for a waiting hold. Create it before any maintenance that must keep the city suspended, and remove it afterwards.
- **Rules beyond Part 4:** the plan defines a confirmed rate limit by the quota data alone, and has no pause, no notice for a silent guard and no rule for a stop that names no task. The script adds: only two hold classes, a sole marker and proven containment; the 15-minute age limit; one quota reading per new stop, even if the pass is cut short; a future reset on every quota window; the same-account record; the saved provider; the shared `unidentified-task` budget; a handover that is final; the pause file; and the guard-silence notice. Each can only leave a hold with the owner, never resume one the plan keeps held. They were chosen in review and are listed with their reasons in the script's docstring. Removing one is a change to Part 4, not a cleanup.
- **Profile changes:** `--provider` must match the installed profile's provider. Change it in the job when the profile changes. A hold the guard recorded for the other provider, or one already confirmed under the other provider, goes to the owner.
- **Claude:** today's guard records provider `cursor` on every CLI exit, so with `--provider claude` the script hands each CLI-exit hold to the owner and can confirm only a time overrun. Automatic restart after a Claude CLI exit needs a guard that records provider `claude` (H3).
- **launchd:** [`restart-after-rate-limit.plist.example`](infra/operator/restart-after-rate-limit.plist.example) runs it every 5 minutes. It is an example: nothing in this repository installs or loads it. Never run the job from the checkout where branches are developed: it would put an unmerged branch's script and `compose.yaml` into service within 5 minutes. Give it its own worktree at a reviewed, merged commit, `git worktree add --detach ~/.local/share/gascity/restart-job MERGED_MAIN_SHA`, and move that worktree only after a change to the script or `compose.yaml` has merged. To use the job after qualification, copy the example to `~/Library/LaunchAgents/local.gascity.restart-after-rate-limit.plist`, fill in the paths and provider, and load it with `launchctl bootstrap gui/$(id -u) FILE`; `launchctl bootout gui/$(id -u)/local.gascity.restart-after-rate-limit` stops it. `PATH` must find `docker` and the provider's CLI; the script logs a missing one on every pass and exits 1. Overlapping runs are safe: the second exits without acting.

## Option C and Composer profile: fresh volumes

Use the [qualified local image](FACTORY_SETUP.md#load-the-image-on-a-new-host), not the stock build. To reproduce the recorded derivative, use the [pinned images and gate-path builder](docs/evidence/suspended-profile-rollout/README.md#exact-local-images-linux-arm64). If the exact parent image is unavailable, load the qualified final image or qualify a new candidate; do not substitute the intermediate image or bypass the pin. The suspended in-place migration and its Tier C checks are retired; the procedure at commit `053a344` is historical.

Choose an unused project name with no containers or volumes. Keep launches frozen and do not copy Cursor login state or create model sessions during preflight. Set `NEW_PROJECT` to the name you chose and `QUALIFIED_IMAGE` to the exact local image ID. Pass `-p "$NEW_PROJECT"` on every Compose command for the replacement through qualification. On the current factory host:

```sh
GASCITY_FACTORY_IMAGE="${QUALIFIED_IMAGE:?Set the verified local image ID}" \
  docker --context desktop-linux compose -p "${NEW_PROJECT:?Set an unused project name}" \
  -f compose.yaml -f infra/compose-qualified.yaml up --no-build --pull never -d --wait city
```

Compare the new container's `.Image` (`docker inspect`) with `QUALIFIED_IMAGE`. In `/factory/city`, run `python3 -I /opt/factory/pilot-workflow/validate-profile.py` and compare its `profile_sha256` to the `shasum -a 256` of the profile this image runs, in the checkout: `profiles/auto-pilot-v1.json` for the [Auto batch image](#auto-batch-image) (the current factory's; on `gascity-factory-luna-v2` it was `profiles/luna-pilot-v1.json`), `profiles/composer-pilot-v2.json` for the [Composer batch image](#batch-image-build-install-and-roll-back), `profiles/luna-pilot-v1.json` for the [Luna batch image](#luna-batch-image), `profiles/haiku-pilot-v1.json` for the Haiku image, `profiles/composer-pilot-v1.json` for the Option C image. The validator checks the protected pack, absolute check paths, and resolved worker provider command. Verify that `/opt/factory/pilot-workflow/cursor-guard` is executable and reports a clear `status`, and run the four `gc doctor` checks from the [setup record](FACTORY_SETUP.md#start-and-verify). Stop on any mismatch. Only then enable model access and qualify the replacement with a pilot that passes `wait` and `review`.

After qualification, set the top-level `name:` in [`compose.yaml`](compose.yaml) to the value of `NEW_PROJECT` and update the [current factory designation](FACTORY_SETUP.md#current-factory). If the image changed, update the default `city.image` pin in `compose.yaml` to `QUALIFIED_IMAGE` too. Clear any rehearsal overrides from the shell and `.env`, then verify that `docker compose config` shows the new project name and qualified image ID before using plain Compose commands.

## Operator-only helper rollout and rollback

The completed install replaced only `/opt/factory/pilot-workflow/pilot-run`; `/usr/local/bin/pilot-run` remains a symlink to it. It used root execution for this root-owned file, syntax/checksum-verified staging, preserved backups and atomic rename. City health remained HTTP 200, session locks were unchanged and no workers started. No image build, restart, `install-config`, reload or pilot launch was required. Per-run checksums, backup paths and smoke results are retained in scratch `operator-install.json` and `final-verification.json`.

For a future reviewed CLI-only replacement (run from the repo root; do not overwrite an unexpected installed version):

1. Record `docker compose ps`, `docker compose exec -T -w /factory/city city gc session list` and the city health response. Verify `docker compose exec -T city readlink /usr/local/bin/pilot-run` is `/opt/factory/pilot-workflow/pilot-run`. Record host `shasum -a 256 infra/pilot-workflow/pilot-run` and installed `docker compose exec -T city sha256sum /opt/factory/pilot-workflow/pilot-run`; compare host bytes with the accepted review snapshot, not just an arbitrary checkout. Record the actual installed preimage for rollback: in the completed install it differed from the host pre-fix snapshot.
2. As root (`docker compose exec -T --user root city sh -ec '…'`), choose a unique backup name under `/root/operator-backups/`, create that directory if needed, and `cp -p /opt/factory/pilot-workflow/pilot-run "$BACKUP"`. Record its checksum and verify it matches the pre-install file. Keep this root-owned, metadata-preserving backup; the completed install also kept a volume-backed copy under `/factory/operator-backups/`, owned by `factory` because of volume permissions.
3. Require an unused staging path, then copy **only** the reviewed host helper: `docker compose cp infra/pilot-workflow/pilot-run city:/tmp/pilot-run.staged`. As root, run `bash -n /tmp/pilot-run.staged`, compare `sha256sum /tmp/pilot-run.staged` with the accepted host hash, and set mode `0755`; confirm owner `root:root`. Confirm staging and target share a filesystem (`stat -c %d` on each). Only then run `mv /tmp/pilot-run.staged /opt/factory/pilot-workflow/pilot-run` as root. If any check fails, stop without replacing the target; remove the stage.
4. Verify installed hash, `0755` mode, `root:root` owner and unchanged symlink. Use `pilot-run status` and `pilot-run wait RUN_ID --timeout 10s` via Compose for a recorded completed run, not a new launch. Recheck health and sessions against the baseline and remove any staging leftovers.

To roll back **only this helper**, select the recorded root-owned backup (set `BACKUP` to its exact path inside the container). Require an unused rollback staging path. As root, `cp -p "$BACKUP" /tmp/pilot-run.rollback`, verify the staged checksum against the recorded pre-install hash, run `bash -n /tmp/pilot-run.rollback`, and check owner/mode and same-filesystem placement as above. Then `mv /tmp/pilot-run.rollback /opt/factory/pilot-workflow/pilot-run`; verify the restored hash, symlink, health and existing-run `status`. Do not restore the whole workflow directory or change live config/state. The root backup, like the replacement, is in the container’s writable layer; preserve it separately before recreation. Rollback is available by this file-replacement method; an actual rollback/reinstall cycle was not part of the completed verification.

## Restart or rehearse

**Before `up` on the existing factory:** Compose recreates the controller if its resolved service configuration or image has changed. To check the configuration, compare these two hashes; if they differ, expect `up` to recreate it:

```sh
docker compose config --hash city
docker inspect --format '{{index .Config.Labels "com.docker.compose.config-hash"}}' "$(docker compose ps -aq city)"
```

Stop new launches, settle active workflows, and close or durably suspend idle model sessions before running `up`. Gas City can resume sleeping sessions after a restart.

`docker compose up -d --wait --wait-timeout 180` uses the local image and retained volumes. Fresh volumes seed configuration from the image; restarting does not reinstall it. For upgrades, settle work before changing the image or configuration and [qualify the replacement image before selecting it](FACTORY_SETUP.md#load-the-image-on-a-new-host). Use the [backup policy](docs/OPERATOR_POLICY.md#upgrades) for volume changes.

Gas City counts the deterministic control dispatcher as a session, so the workspace cap is two: dispatcher plus one model seat. The helper launches one pilot workflow at a time. The current image keeps the pinned test-driven development and verification skills under `/opt/factory/skills/`; it does not import the stock Superpowers workflow or Compound Engineering.

Run `bash infra/tests/rehearse-pilot.sh` for the gates, `bash infra/tests/rehearse-pilot.sh isolation` for scope and failed-run isolation, or `bash infra/tests/rehearse-pilot.sh restart` for the restart drill. These replace Cursor with a fixture in a disposable container with no network or access to live volumes. The isolation suite rejects a test edit and a separate non-test out-of-scope file, retains failed commits plus injected dirty/untracked residue, then checks that a successor starts clean at the same base/profile/config and passes without inheriting either failed commit. Failed runs remain unreviewable and `main` remains unchanged. This is engineering isolation for the disposable pilot, not a hostile-worker sandbox. The restart drill restarts after the implementer claims its bead but before it writes anything; it checks that a second launch is refused and the original workflow reaches a reviewable commit. It does not establish recovery from partial edits or an unreported commit.
