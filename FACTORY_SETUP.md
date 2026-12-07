# First Gas City: setup record

This records how `first-factory` was built and how to reproduce it. The [README](README.md) is the quick operating guide; the [setup brief](gas_city_software_factory_setup_brief.md) explains the factory’s goals and later phases.

## What was set up

On December 6, 2026, the workspace contained the setup brief but no Git repo, city, or pilot. We initialized a local setup repo and put the factory in Docker Compose. Gas City runs inside the `city` service; the Mac’s `gc` alias (short for `git commit --verbose`), native CLI, and Cursor login are not dependencies.

- [`compose.yaml`](compose.yaml) defines the container and volumes. The container runs as the non-root `factory` user, drops Linux capabilities, and mounts neither the host home directory nor the Docker socket. The supervisor API listens on container loopback; no host ports are published.
- [`infra/Dockerfile`](infra/Dockerfile) pins the Go 1.27.3 Bookworm base image by digest. [`infra/install-tools.sh`](infra/install-tools.sh) downloads and checksums Gas City **1.5.1**, Beads **1.3.2**, Dolt **2.6.0**, and Cursor CLI **2026.11.11-043ef28**. The installer supports Linux arm64 and amd64; the bootstrap was verified on Linux arm64 under Docker Desktop.
- [`city/city.toml`](city/city.toml) selects `builtin:cursor` with `composer-2.5` and skips the stock `mol-dog-stale-db` order because it creates model-backed maintenance work. Deterministic maintenance stays enabled. The bootstrap cap of one became two when the pilot added the deterministic Formula v2 dispatcher: one dispatcher and one sequential model role. [`city/pack.toml`](city/pack.toml) pins the upstream `bd` and `core` imports to a Git commit.
- [`infra/start-city.sh`](infra/start-city.sh) seeds a dependency-free Go pilot from [`pilot/`](pilot/), commits its baseline in the container, initializes `/factory/city` from the image template, and registers the `pilot` rig (`plt` prefix, `main` branch). It runs `gc supervisor run` as a child process and forwards container shutdown, so it doesn’t need a host service manager. The pilot has no Git remote; no publishing is configured.

## Reproduce from a fresh checkout

Use Docker with the Compose plugin and access to the image and release download registries. A cloud Linux VM can use the same files over SSH; no Mac tools are required. Run these from the root of the setup repo:

```sh
docker compose up --build --wait --wait-timeout 180
docker compose exec -T city sh -ec 'uname -m; go version; gc version; bd version; dolt version; cursor-agent --version'
docker compose exec -T -w /factory/city city gc rig list
docker compose exec -T -w /factory/city city gc doctor --check config-valid,config-refs,config-semantics,controller
docker compose exec -T -w /factory/city city gc session list
docker compose exec -T -w /factory/pilot city go test -count=1 ./...
```

Expect a healthy `city` service, `first-factory` HQ and the `pilot` rig at `/factory/pilot`, passing config and Go checks, and no chat sessions before you open one. These checks do not require a Cursor login or send a model prompt. To rehearse on a machine that already has the factory, add `-p gascity-rehearsal` after `docker compose` on **every** command to use a separate set of volumes.

### Connect the model

Use an interactive terminal (Cursor or iTerm on the Mac; an SSH session with a TTY on a VM):

```sh
docker compose exec -e NO_OPEN_BROWSER=1 city cursor-agent login
docker compose exec city cursor-agent status
docker compose exec city cursor-agent models | awk '$1 == "composer-2.5" { print; found=1 } END { exit !found }'
```

Open the login URL printed by the CLI in your browser. The login lives in the container’s `city-home` volume; do not copy it from another host. Before a model request, verify the intended allowance and on-demand setting in the Cursor account. If the exact model is unavailable, stop there; don’t substitute Auto. The [README](README.md#connect-composer) has the direct CLI probe and the Gas City-managed probe. Each probe sends a real model request; neither is needed for infrastructure verification.

## Preserve state and apply config changes

- `city-data` holds `/factory/city` (live config and Beads data), `/factory/pilot` (the pilot’s Git repo and working tree), and `/factory/pilot-runs` (the workflow worktrees and artifacts). `city-home` holds `/home/factory` (supervisor registry, caches, and Cursor login). A restart preserves both. `docker compose stop` pauses the factory; `docker compose up -d --wait` resumes it. `docker compose down --volumes` deletes both volumes for the selected project, including pilot history and login.
- `city/` and `pilot/` are image inputs, not live bind mounts. First boot seeds them into the volumes. Rebuilding the image does **not** overwrite the live copies. Record config changes in the source files for future boots and apply them separately to an existing city. Review the live copy first: it may have its own rig entries or operator edits.
- For a template-only change, stage the changed files inside the container and replace only those files under `/factory/city/agents/<template>/` as `factory`. Install prompt files before config that references them. Reload with `docker compose exec -T -w /factory/city city gc reload`, then check `gc config show` and `gc doctor` in that directory. Reload can restart sessions whose config changed. Use `gc prime --strict <template>` to check the resolved prompt without starting a session. Do not copy the seed `city.toml` wholesale onto an existing city.
- To start fresh in the cloud, bring the source checkout and sign in again. To move the **existing** factory, plan a separate backup and restore of the live city and pilot data; a fresh build won’t migrate either. Cross-host state restore has not been tested.

## What we learned and verified

- The initial setup retained its local Git repo and a closed test bead across a restart. A separate Compose rehearsal with empty volumes also passed the bootstrap, config, and pilot Go checks and started with zero chat sessions, without signing in to Cursor.
- The direct Cursor CLI probe requested `composer-2.5` and got `FACTORY_SMOKE_OK`, with `Composer 2.5` and login authentication in the CLI’s initialization output. That is CLI-reported model evidence, not independent server-side verification or a billing measurement.
- On Gas City 1.5.1, the first smoke template used `max_active_sessions = 1`, which made it a singleton pool. With no queued work, the controller drained the session and tmux closed; the logs showed the stop came from Gas City, not Cursor’s terminal. Without a local prompt, the template also inherited worker instructions.
- The corrected [`cursor-smoke`](city/agents/cursor-smoke/) template sets `max_active_sessions = 0` to disable automatic pool starts while still allowing an explicit `gc session new`. Its own [`prompt.md`](city/agents/cursor-smoke/prompt.md) asks for `FACTORY_SMOKE_OK`, no tools, and no work claims. An isolated run with a stub Cursor CLI verified the launch, prompt, and close command. The subsequent live Gas City-managed `composer-smoke` session returned `FACTORY_SMOKE_OK` with the template configured to request `composer-2.5`. This verified the managed session path, not routing for the workflow roles.
- The [pilot runbook](PILOT_RUNBOOK.md) records `pilot-run wait RUN_ID --timeout 15m`, recovery and the [operator-only rollout/rollback](PILOT_RUNBOOK.md#operator-only-helper-rollout-and-rollback). The reviewed helper is installed in the running container: checksum-verified staging and atomic replacement of `/opt/factory/pilot-workflow/pilot-run`, with backups and no rebuild, restart or config change. All 82 regressions passed on macOS Bash 3.2 and Linux Bash; installed-command checks passed for two existing completed runs without starting workers. Reproduce isolated regressions with `bash infra/tests/wait-pilot-unit.sh` (Bash, jq, Python 3). Fresh event delivery, event-store rotation continuity and Pi model-turn notification remain unverified; this is not overall Phase 1 acceptance. CE and the stock Superpowers workflow remain disabled.
- Rebuild reproducibility: host `infra/pilot-workflow/pilot-run` already contains the reviewed helper; `infra/Dockerfile` copies it into the image and creates the command symlink. A future authorized rebuild therefore includes it; the operator-only install changed the running container, not its image. Recreating from the old image would lose that replacement. No `install-config` or reload is needed for a CLI-only update; formula/template changes remain separate. Keep per-run hashes, backup paths and smoke logs in the operator’s scratch evidence, not this setup record.
- **Phase 1 scope/isolation checkpoint (December 7, 2026):** `bash infra/tests/rehearse-pilot.sh isolation` passed a three-run, no-model sequence: reject an unauthorized test edit, separately reject a committed non-test file outside scope, then pass a fresh run from the same base/profile/config while both failed worktrees retain committed, dirty and untracked diagnostic residue. Both new worktrees are checked clean at the recorded base before dispatch; failed commits are not ancestors of the accepted result and `main` stays unchanged. This closes the explicit scope/reuse evidence gap without changing the production gates or deleting failed-run evidence. The existing five-case `gates` rehearsal also passed; independent Sol review found no defects. These tests use a network-disabled disposable container with the fixture CLI, no live volumes or login; no live install/restart or model request was needed. [Evidence](docs/evidence/2026-12-07-phase1-safety/README.md) records the checks and source identities.
- The [offline rehearsal](infra/tests/rehearse-pilot.sh) passed the positive case, rejected all four negative cases, and recovered the original workflow after a restart between implementation claim and first edit. Before rebuilding, close or durably suspend idle model sessions: Gas City previously revived a merely sleeping smoke session during an upgrade.
- **First live pilot (December 6, 2026):** `run-Sf0oHzTS` / workflow `ff-s9y` closed with `pass`. The red gate accepted test commit `51059e3b164eb6245f8278c9aa271ab39654f976`; the green gate accepted implementation commit `326331e32eaa89f3a403981213e42c69dd8c695f`. `pilot-run review` displayed the verified diff, and `main` stayed unchanged. The manifest and gate artifacts remain in `/factory/pilot-runs/run-Sf0oHzTS`. Both roles requested Composer 2.5; this checkpoint does not establish independent served-model or billing attribution.
- The [green check](infra/pilot-workflow/check) now stops on a failed Go suite before building or probing the CLI. This helper is baked into the image: after the offline rehearsal, `docker compose up --build -d --wait city` updates an idle factory without reinstalling its volume-backed configuration. The upgrade preserved the first pilot’s commits and evidence.
- The [comparison workload](PILOT_RUNBOOK.md#frozen-comparison-workload) uses the disposable catalog CLI, not a product repository. Prepare `whitespace`, `help`, and `quiet` independently from the pinned seed. On an existing city, run `pilot-run install-config` after rebuilding to install the additional `catalog-cli` formula; the original bare `prepare` still runs the whitespace exercise from `main`.
- The first live `help` (`run-oF5PgGek`) and `quiet` (`run-F0EVhmfk`) runs used the same seed and configuration; each passed both gates on its first attempt and left `main` unchanged. The run IDs locate their manifests, accepted commits, and gate evidence on `city-data`.

## Current Phase 1 blocker: provider-error stopping

On December 7, the bounded, no-model `bash infra/tests/probe-provider-error.sh quota` diagnostic exposed automatic retry after a synthetic Cursor quota startup error: one workflow launch produced two CLI starts about 31 seconds apart, both explicitly requesting `composer-2.5`, while the workflow stayed pending. It exited 1 on the second start and removed only its disposable container. The native provider-health reader treats missing/stale health entries as healthy; it does not classify CLI errors itself. The formula's one-attempt gate limit therefore must not be mistaken for a stop-on-provider-error guarantee.

No fallback, real quota exhaustion, unlimited retry behavior, or actual served model was established. [Preserved diagnostic evidence](docs/evidence/2026-12-07-phase1-safety/README.md) includes invocation arguments, workflow state, container logs and reproduction limits.

**Offline recovery verified; no live guard.** The original `gc sling` routes the workflow root to the test author. After restart the controller reopened that root; the author's post-close drain call claimed it instead of draining. For new workflows, the experimental launcher uses native `gc formula cook`: leaves and checks keep their explicit routes, but the root has no worker route. Following independent review, the guard reserves the single seat durably **before** starting Cursor, holds on failure, and uses native suspension, exact incident acknowledgement and separate resume. Reproduce with `bash infra/tests/rehearse-cursor-guard.sh quota entrypoint restart cook`. Quota, rate-limit, unavailable-model and fresh controls passed both gates on their original workflows, with clean `main` and no leftover reservation. [Evidence, unit checks and deployment limits](docs/evidence/2026-12-07-guard-diagnosis/README.md). Independent review accepted the experiment but **blocked installation**: the PATH override masks Cursor account commands, and bounded termination of the CLI and its children is unverified. Neither launcher nor provider changed in production; this does not repair an already slung workflow.

Planner/classifier/context-pack integration, broader batch acceptance, per-role model attribution and PR delivery also remain open; local review is not PR delivery.

## Optional: review a completed pilot without rerunning it

The shadow reviewer is not a factory role or an acceptance gate. Build a static packet from the task, the base-to-candidate `git diff`, and the source and tests at the recorded candidate commit. Leave out gate results, oracle cases, and author conversations.

Use the running city's image in a disposable `docker run --rm --read-only` container on Docker's default bridge, **not** `docker compose exec` inside the city. Start in an empty `/review` directory; give the CLI temporary storage for `/tmp` and `/home/factory`, and cover `/opt/factory` and `/usr/local/bin` with empty read-only tmpfs mounts to hide the baked-in factory files and tools. Mount only the packet and the existing CLI login file read-only. For the default Compose project, the login mount is `type=volume,source=gascity-factory_city-home,volume-subpath=.config/cursor/auth.json,target=/home/factory/.config/cursor/auth.json,readonly,volume-nocopy`. Do not mount `city-data`, the whole home volume, or the Docker socket.

Bypass the city's startup command and invoke `/opt/cursor-agent/cursor-agent --print --mode ask --model composer-2.5 --output-format stream-json --trust` with the packet text as the prompt, without resuming a session. Keep the result separate from the gates. The first review of `326331e` reported no findings and emitted no tool-call events; the CLI reported Composer 2.5 and token usage, not a billed cost.
