# First Gas City: setup record

This records the current `first-factory` deployment and how to load its qualified image on another host. The [README](README.md) is the quick operating guide; the [setup brief](gas_city_software_factory_setup_brief.md) explains the factory’s goals and later phases.

## What was set up

On December 6, 2026, the workspace contained the setup brief but no Git repo, city, or pilot. We initialized a local setup repo and put the factory in Docker Compose. Gas City runs inside the `city` service; the Mac’s `gc` alias (short for `git commit --verbose`), native CLI, and Cursor login are not dependencies. Host-side Pi may use a separate Mac Cursor login and the Pi `cursor` provider for operator subagents; that route does not supply factory workers, container credentials, or `city-home` login state.

- [`compose.yaml`](compose.yaml) defines the container and volumes. The container runs as the non-root `factory` user, drops Linux capabilities, and mounts neither the host home directory nor the Docker socket. The supervisor API listens on container loopback; no host ports are published.
- [`infra/Dockerfile`](infra/Dockerfile) pins the Go 1.27.3 Bookworm base image by digest. [`infra/install-tools.sh`](infra/install-tools.sh) downloads and checksums Gas City **1.5.1**, Beads **1.3.2**, Dolt **2.6.0**, and Cursor CLI **2026.11.11-043ef28**. The installer supports Linux arm64 and amd64; the bootstrap was verified on Linux arm64 under Docker Desktop.
- [`city/city.toml`](city/city.toml) selects `builtin:cursor` with `composer-2.5` and skips the stock `mol-dog-stale-db` order because it creates model-backed maintenance work. Deterministic maintenance stays enabled. The bootstrap cap of one became two when the pilot added the deterministic Formula v2 dispatcher: one dispatcher and one sequential model role. [`city/pack.toml`](city/pack.toml) pins the upstream `bd` and `core` imports to a Git commit.
- [`infra/start-city.sh`](infra/start-city.sh) seeds a dependency-free Go pilot from [`pilot/`](pilot/), commits its baseline in the container, initializes `/factory/city` from the image template, and registers the `pilot` rig (`plt` prefix, `main` branch). It runs `gc supervisor run` as a child process and forwards container shutdown, so it doesn’t need a host service manager. The pilot has no Git remote; no publishing is configured.

## Current factory

On the `desktop-linux` Docker context, project `gascity-factory-auto-v5` runs service `city` with the batch image and [`auto-pilot-v1`](profiles/auto-pilot-v1.json) on a normal Compose network. It was installed on January 1, 2027 on fresh volumes, with the Cursor login copied volume to volume from `gascity-factory-auto-v4`. A single-bead `help` pilot, `run-BUBfqXeO`, and then one live batch, `run-g7VHDGkY`, passed on it ([record](docs/evidence/2027-01-01-auto-v5-install.md)).

Both worker roles and the planner ask for `auto`: Cursor picks the model for each call, so results name no model. Don't pool them with those of another profile ([Auto batch image](PILOT_RUNBOOK.md#auto-batch-image)). Auto is third in the [model order](AGENTS.md#model-runs-and-dispatch); both Cursor pools read 100% for these runs.

Compose defaults to the local image ID `sha256:e49cbca3fa551da0b6fee92aecad6c6fdb71e2d0f34cba2b51c505b0e5123967`. It was built from commit `7965bf6` on the pinned Option C image. On the factory host it is tagged `gascity-factory-batch:auto-pilot-v1-auto-v5`. Compose never pulls or builds the live image. `GASCITY_FACTORY_IMAGE` is an explicit override for a separately qualified local image. Do not use the stock build on these volumes.

SHA-256 of the gate files under `/opt/factory` in the running container, each equal to the source at `7965bf6`:

| File | Source | SHA-256 |
| --- | --- | --- |
| `pilot-workflow/check` | [`infra/pilot-workflow/check`](infra/pilot-workflow/check) | `74fa7825c886da0ca94757e6b3411151c76f4dcb52d075a9448f27e47b1e75fe` |
| `bead_judge/judge.py` | [`infra/bead_judge/judge.py`](infra/bead_judge/judge.py) | `c853e866d6fe8da670085c2ccbf62969dc46cf5ba1d342b6011c9215335417cc` |
| `pilot-workflow/batch-stage` | [`infra/pilot-workflow/batch-stage`](infra/pilot-workflow/batch-stage) | `4da446e1187d9c5ab864feefb072852bb3dfcacd876bb7ae4e838b67353989ef` |

### Previous factories

All are stopped, with their volumes kept. To go back to one, follow [the batch image roll back order](PILOT_RUNBOOK.md#batch-image-build-install-and-roll-back). Never start one factory's image on another's volumes. Their volumes may be deleted after a verified snapshot, now that a batch has been accepted.

| Project | Profile | Image |
| --- | --- | --- |
| `gascity-factory-luna-v2` | [`luna-pilot-v1`](profiles/luna-pilot-v1.json) ([record](docs/evidence/2026-12-29-phase-1b-live-batches.md)) | `sha256:a9859aa2cf339228447751600602b848647d52b6e86c398a830797d07817f0bb` (`gascity-factory-batch:luna-pilot-v1`), built from `f639302`. It lacks [#121](https://github.com/mikkel250/gasCity/pull/121)'s test-author prompt and the later implementer prompt. For new Luna runs, build and qualify a new `--luna` image on fresh volumes |
| `gascity-factory-auto-v4` | [`auto-pilot-v1`](profiles/auto-pilot-v1.json) ([record](docs/evidence/2026-12-31-auto-v4-install.md)) | `sha256:cd4bd23f7e4773dea1e8dd5f57ec112d82d20e66eaa525dff8fbf2986085179b` (`gascity-factory-batch:auto-pilot-v1-auto-v4`), built from `9e81116`. A retry on it can miss the failed assertion ([#151](https://github.com/mikkel250/gasCity/pull/151)) |
| `gascity-factory-auto-v3` | [`auto-pilot-v1`](profiles/auto-pilot-v1.json) ([record](docs/evidence/2026-12-30-auto-batches.md)) | `sha256:31f1bfc9c1b33d39e4044aa972587271b5a40dfc21798cb2a91ca49a458630c6` (`gascity-factory-batch:auto-pilot-v1-u4`), built from `76c9a1e`. It lacks the 1 to 4 bead formulas, `stockroom` support, the single-bead gate's own Go build cache and the fixed `PATH`, so workers can plant programs on its `PATH` ([what changed](docs/evidence/2026-12-31-auto-v5-install.md#what-auto-v3-lacks)) |
| `gascity-factory-auto-v2` | [`auto-pilot-v1`](profiles/auto-pilot-v1.json) ([record](docs/evidence/2026-12-30-auto-batches.md)) | `sha256:508244620f0f6f57dac1ce5c1e520a530194d3fdd429e82dddd7977ebe005681` (`gascity-factory-batch:auto-pilot-v1-auto-v2`) |
| `gascity-factory-luna-v1` | [`luna-pilot-v1`](profiles/luna-pilot-v1.json) | `sha256:131534231038cf3ac0e1f2fda3f6b167b569591b4e44c5b61c36bba17d673ae5`; its workers can't find `go` in a login shell |
| `gascity-factory-auto-v1` | [`auto-pilot-v1`](profiles/auto-pilot-v1.json) ([record](docs/evidence/2026-12-29-auto-factory-install.md)) | `sha256:aaeb18730c8aa2a1b5e950177ccee495780c0b0ff784a34b6f6259c0068416b0` (`gascity-factory-batch:auto-pilot-v1`) |
| `gascity-factory-clean-v1` | [`composer-pilot-v1`](profiles/composer-pilot-v1.json) | `sha256:fa60fe64f773243d44c02f219bf87d6c025f07d780c441a621a1e84c6e5d38e9` (`gascity-factory-option-c:composer-pilot-v1`) |

### Load the image on a new host

Both blocks below read the image from `compose.yaml` alone, ignoring `.env`, `GASCITY_FACTORY_IMAGE` and `COMPOSE_FILE`, and stop unless it is the recorded ID. Each runs in a subshell, so a failure doesn't close your terminal.

Export from the factory host. `docker save` does not include live volumes or Cursor login:

```sh
(
  set -eu
  recorded=sha256:e49cbca3fa551da0b6fee92aecad6c6fdb71e2d0f34cba2b51c505b0e5123967
  unset GASCITY_FACTORY_IMAGE COMPOSE_FILE
  image=$(docker compose --env-file /dev/null -f compose.yaml config --images)
  test "$image" = "$recorded" || { echo "compose.yaml does not pin $recorded" >&2; exit 1; }
  docker image tag "$recorded" gascity-factory-batch:auto-pilot-v1-auto-v5
  docker image save -o gascity-auto-image.tar gascity-factory-batch:auto-pilot-v1-auto-v5
)
```

Transfer the archive privately to the new Linux ARM64 Docker host. From the checkout there, load it and verify its ID:

```sh
(
  set -eu
  recorded=sha256:e49cbca3fa551da0b6fee92aecad6c6fdb71e2d0f34cba2b51c505b0e5123967
  unset GASCITY_FACTORY_IMAGE COMPOSE_FILE
  image=$(docker compose --env-file /dev/null -f compose.yaml config --images)
  test "$image" = "$recorded" || { echo "compose.yaml does not pin $recorded" >&2; exit 1; }
  docker image load -i gascity-auto-image.tar
  loaded=$(docker image inspect --format '{{.Id}}' gascity-factory-batch:auto-pilot-v1-auto-v5)
  test "$loaded" = "$recorded" || { echo "loaded image is $loaded, not $recorded" >&2; exit 1; }
)
```

A checkout alone cannot reproduce the qualified image. [`build-image.sh --auto`](PILOT_RUNBOOK.md#auto-batch-image) needs the pinned local Option C image as its parent ([build evidence](docs/evidence/suspended-profile-rollout/README.md)), and a rebuild from the same tree gets a different image ID, so it is a new candidate to qualify. A stock build or a passing stock rehearsal does not qualify a live image.

### Start and verify

On the existing factory, follow the [restart precautions](PILOT_RUNBOOK.md#restart-or-rehearse) before `up`.

From the repo root, after the pinned image is available:

```sh
docker compose up -d --wait --wait-timeout 180
docker compose exec -T city sh -ec 'uname -m; go version; gc version; bd version; dolt version; cursor-agent --version'
docker compose exec -T -w /factory/city city gc rig list
docker compose exec -T -w /factory/city city gc doctor --check config-valid,config-refs,config-semantics,controller
docker compose exec -T -w /factory/city city gc session list
docker compose exec -T -w /factory/pilot city go test -count=1 ./...
```

Expect a healthy `city` service, `first-factory` HQ and the `pilot` rig at `/factory/pilot`, passing config and Go checks, and no chat sessions before you open one. These checks do not require a Cursor login or send a model prompt. To rehearse the stock bootstrap, use `docker compose -p gascity-stock-bootstrap -f compose.yaml -f infra/compose-bootstrap.yaml up --build -d --wait`. Always pass `-p` with an unused disposable project name on every stock command, including cleanup, so `COMPOSE_PROJECT_NAME` (including one in `.env`) cannot select the live project. Use the same project name and files for each rehearsal command. Keep `--build` to refresh the stock image.

### Connect the model

Use an interactive terminal (Cursor or iTerm on the Mac; an SSH session with a TTY on a VM):

```sh
docker compose exec -e NO_OPEN_BROWSER=1 city cursor-agent login
docker compose exec city cursor-agent status
```

Open the login URL printed by the CLI in your browser. The login lives in the container’s `city-home` volume; do not copy it from another host. Use included Cursor allowance only, per `AGENTS.md`. The current factory's profile asks for `auto`; never change the profile inside a run or batch. The [README](README.md#connect-composer) has the Composer CLI probe and the Gas City-managed probe (which asks for `auto` on this image). Each probe sends a real model request; neither is needed for infrastructure verification.

## Phase 1a acceptance

The clean instance passed two suspended healthy boots on December 16. On December 17, the networked replacement became healthy and passed all four `gc doctor` checks ([cutover record](https://github.com/mikkel250/gasCity/commit/2347f5c)). After dispatch resumed, the real `help` pilot `run-w91FG31z` (workflow `ff-cq3`) passed red at `d009bc62aa34f125d601d6fa508b0b04c4f39674` and green at `05af3ca658df6d1a286af8acd730860b8cda9df1`. `pilot-run wait` returned pass and `pilot-run review` verified the local diff. Option C's acceptance checks confirmed unchanged `main` and configuration and matching profile identity. Nothing was published from the worker container. The guard was clear after the run.

The original factory and rehearsal volumes were removed after verifying their snapshot hashes. The original backup remains at `~/.local/state/gascity/backups/20261214T203329Z`; the rehearsal snapshot is `20261217T213811Z-retired-rehearsals` in the same directory. Phase 1b started with the [Catalog CLI batch workload](docs/plans/phase-1b-catalog-batch.md).

## Preserve state and apply config changes

Factory state is disposable. Follow [`docs/OPERATOR_POLICY.md`](docs/OPERATOR_POLICY.md): snapshot before destructive volume changes, then pick the simplest upgrade route. Follow the [fresh-volume procedure](PILOT_RUNBOOK.md#option-c-and-composer-profile-fresh-volumes) for a replacement. Update the single factory designation above only after the replacement qualifies.

- `city-data` holds `/factory/city` (live config and Beads data), `/factory/pilot` (the pilot’s Git repo and working tree), and `/factory/pilot-runs` (the workflow worktrees and artifacts). `city-home` holds `/home/factory` (supervisor registry, caches, and Cursor login). A restart preserves both. `docker compose stop` pauses the factory; `docker compose up -d --wait` resumes it. `docker compose down --volumes` deletes both volumes for the selected project, including pilot history and login.
- `city/` and `pilot/` are image inputs, not live bind mounts. First boot seeds them into the volumes. Rebuilding the image does **not** overwrite the live copies. Record config changes in the source files for future boots and apply them separately to an existing city. Review the live copy first: it may have its own rig entries or operator edits.
- For a template-only change, stage the changed files inside the container and replace only those files under `/factory/city/agents/<template>/` as `factory`. Install prompt files before config that references them. Reload with `docker compose exec -T -w /factory/city city gc reload`, then check `gc config show` and `gc doctor` in that directory. Reload can restart sessions whose config changed. Use `gc prime --strict <template>` to check the resolved prompt without starting a session. Do not copy the seed `city.toml` wholesale onto an existing city. On the current factory, the two workers' prompts come from [`infra/pilot-profile/v2/agents/`](infra/pilot-profile/v2/agents/). The city config and `agent.toml` files come from [`infra/pilot-profile/v2/auto/`](infra/pilot-profile/v2/auto/). Take them from there or from `/opt/factory/city-template/` in the image, never from `city/agents/`: those ask for `composer-2.5`, which the validator and `cursor-guard` refuse beside the Auto profile. Before resuming dispatch, run `python3 -I /opt/factory/pilot-workflow/validate-profile.py` in `/factory/city`.
- To start fresh in the cloud, bring the source checkout, load the qualified image, and sign in again. To move the existing factory, follow the [backup and restore policy](docs/OPERATOR_POLICY.md). Cross-host restore has not been tested; treat backups as same-machine recovery until verified.

## What we learned and verified

- The initial setup retained its local Git repo and a closed test bead across a restart. A separate Compose rehearsal with empty volumes also passed the bootstrap, config, and pilot Go checks and started with zero chat sessions, without signing in to Cursor.
- The direct Cursor CLI probe requested `composer-2.5` and got `FACTORY_SMOKE_OK`, with `Composer 2.5` and login authentication in the CLI’s initialization output. That is CLI-reported model evidence, not independent server-side verification or a billing measurement.
- On Gas City 1.5.1, the first smoke template used `max_active_sessions = 1`, which made it a singleton pool. With no queued work, the controller drained the session and tmux closed; the logs showed the stop came from Gas City, not Cursor’s terminal. Without a local prompt, the template also inherited worker instructions.
- The corrected [`cursor-smoke`](city/agents/cursor-smoke/) template sets `max_active_sessions = 0` to disable automatic pool starts while still allowing an explicit `gc session new`. Its own [`prompt.md`](city/agents/cursor-smoke/prompt.md) asks for `FACTORY_SMOKE_OK`, no tools, and no work claims. An isolated run with a stub Cursor CLI verified the launch, prompt, and close command. The subsequent live Gas City-managed `composer-smoke` session returned `FACTORY_SMOKE_OK` with the template configured to request `composer-2.5`. This verified the managed session path, not routing for the workflow roles.
- The [pilot runbook](PILOT_RUNBOOK.md) records `pilot-run wait RUN_ID --timeout 15m`, recovery and the [operator-only rollout/rollback](PILOT_RUNBOOK.md#operator-only-helper-rollout-and-rollback). The reviewed helper is installed in the running container: checksum-verified staging and atomic replacement of `/opt/factory/pilot-workflow/pilot-run`, with backups and no rebuild, restart or config change. All 82 regressions passed on macOS Bash 3.2 and Linux Bash; installed-command checks passed for two existing completed runs without starting workers. Reproduce isolated regressions with `bash infra/tests/wait-pilot-unit.sh` (Bash, jq, Python 3). Fresh event delivery, event-store rotation continuity and Pi model-turn notification remain unverified; this is not overall Phase 1 acceptance. CE and the stock Superpowers workflow remain disabled.
- Rebuild reproducibility: host `infra/pilot-workflow/pilot-run` already contains the reviewed helper; `infra/Dockerfile` copies it into the image and creates the command symlink. This describes the stock build; the current Compose default uses the pinned image and does not rebuild. The historical operator-only install changed the running container, not its image. No `install-config` or reload is needed for a CLI-only update; formula/template changes remain separate. Keep per-run hashes, backup paths and smoke logs in the operator’s scratch evidence, not this setup record.
- **Phase 1 scope/isolation checkpoint (December 7, 2026):** `bash infra/tests/rehearse-pilot.sh isolation` passed a three-run, no-model sequence: reject an unauthorized test edit, separately reject a committed non-test file outside scope, then pass a fresh run from the same base/profile/config while both failed worktrees retain committed, dirty and untracked diagnostic residue. Both new worktrees are checked clean at the recorded base before dispatch; failed commits are not ancestors of the accepted result and `main` stays unchanged. This closes the explicit scope/reuse evidence gap without changing the production gates or deleting failed-run evidence. The existing five-case `gates` rehearsal also passed; independent Sol review found no defects. These tests use a network-disabled disposable container with the fixture CLI, no live volumes or login; no live install/restart or model request was needed. [Evidence](docs/evidence/2026-12-07-phase1-safety/README.md) records the checks and source identities.
- The [offline rehearsal](infra/tests/rehearse-pilot.sh) passed the positive case, rejected all four negative cases, and recovered the original workflow after a restart between implementation claim and first edit. Before rebuilding, close or durably suspend idle model sessions: Gas City previously revived a merely sleeping smoke session during an upgrade.
- **First live pilot (December 6, 2026):** `run-Sf0oHzTS` / workflow `ff-s9y` closed with `pass`. The red gate accepted test commit `51059e3b164eb6245f8278c9aa271ab39654f976`; the green gate accepted implementation commit `326331e32eaa89f3a403981213e42c69dd8c695f`. `pilot-run review` displayed the verified diff, and `main` stayed unchanged. The manifest and gate artifacts remain in `/factory/pilot-runs/run-Sf0oHzTS`. Both roles requested Composer 2.5; this checkpoint does not establish independent served-model or billing attribution.
- The [green check](infra/pilot-workflow/check) now stops on a failed Go suite before building or probing the CLI. The historical image rebuild preserved the first pilot’s commits and evidence. The current Compose default does not build an image.
- The [comparison workload](PILOT_RUNBOOK.md#frozen-comparison-workload) uses the disposable catalog CLI, not a product repository. Prepare `whitespace`, `help`, and `quiet` independently from the pinned seed. On an existing city, run `pilot-run install-config` after rebuilding to install the additional `catalog-cli` formula; the original bare `prepare` still runs the whitespace exercise from `main`.
- The first live `help` (`run-oF5PgGek`) and `quiet` (`run-F0EVhmfk`) runs used the same seed and configuration; each passed both gates on its first attempt and left `main` unchanged. The run IDs locate their manifests, accepted commits, and gate evidence on `city-data`.

**Review fixes:** Docker build inputs now exclude `.env`, `.env.*` and `.config/cursor/` at any depth (a build-input rule, not a file in an image). The bootstrap and red-check fixes are installed with the current batch image; the image of `gascity-factory-clean-v1` lacks them. Fresh bootstrap preserves the frozen seed commit and verifies `.beads/config.yaml` is trackable after rig registration. `bash infra/tests/red-contract.sh` verifies the append-only, flat-test contract; `bash infra/tests/rehearse-pilot.sh gates` passed all five cases. The paired cook candidate also recovered the original `help` workflow `ff-1d3` across a synthetic quota failure and restart with the revised check and prompt (`bash infra/tests/rehearse-cursor-guard.sh quota command restart cook help`).

<a name="current-phase-1-blocker-provider-error-stopping"></a>

## Historical guard development: provider-error stopping

On December 7, the bounded, no-model `bash infra/tests/probe-provider-error.sh quota` diagnostic exposed automatic retry after a synthetic Cursor quota startup error: one workflow launch produced two CLI starts about 31 seconds apart, both explicitly requesting `composer-2.5`, while the workflow stayed pending. It exited 1 on the second start and removed only its disposable container. The native provider-health reader treats missing/stale health entries as healthy; it does not classify CLI errors itself. The formula's one-attempt gate limit therefore must not be mistaken for a stop-on-provider-error guarantee.

No fallback, real quota exhaustion, unlimited retry behavior, or actual served model was established. [Preserved diagnostic evidence](docs/evidence/2026-12-07-phase1-safety/README.md) includes invocation arguments, workflow state, container logs and reproduction limits.

**Original offline recovery checkpoint.** The original `gc sling` routes the workflow root to the test author. After restart the controller reopened that root; the author's post-close drain call claimed it instead of draining. For new workflows, the experimental launcher uses native `gc formula cook`: leaves and checks keep their explicit routes, but the root has no worker route. Following independent review, the guard reserves the single seat durably **before** starting Cursor, holds on failure, and uses native suspension, exact incident acknowledgement and separate resume. Reproduce with `bash infra/tests/rehearse-cursor-guard.sh quota entrypoint restart cook`. Quota, rate-limit, unavailable-model and fresh controls passed both gates on their original workflows, with clean `main` and no leftover reservation. [Evidence, unit checks and deployment limits](docs/evidence/2026-12-07-guard-diagnosis/README.md). Independent review accepted the experiment but **blocked installation**: the PATH override masks Cursor account commands, and bounded termination of the CLI and its children is unverified.

**Worker-only `command`-layout & real CLI probe (December 7, before live installation):** Follow-up offline verification switched from PATH shadowing to GC's provider `[providers.cursor] command = "/opt/factory/pilot-workflow/cursor-guard"` (leaving operator `cursor-agent status/login/models` untouched) paired with `gc formula cook`. Unit checks (`cursor-guard-unit.sh`, 30 assertions), `rehearse-cursor-guard.sh` (`help`, `quiet`, `rate-limit`, `model-unavailable`), and `rehearse-worker-lifecycle.sh` (`lifecycle`, `held-wake`, `rollback-only`, and re-verified `settled` with `1s`/`17s`/`35s` stop times, zero `config-drift` on the settled session, and byte-for-byte preimage restore) passed in disposable `--network none` containers (`docs/evidence/2026-12-07-worker-guard/`). The earlier `verified-settled.log` exit 1 captured `draining` after all four processes had already exited in `13s`; the successful `2l00ZArk` run checked for session settlement separately. Negative control `city-pause-only.log` confirmed `gc suspend` inhibits new starts only and does **not** terminate an already-running pinned CLI; explicit `gc session suspend <id>` terminated the full `wrapper`/`cli`/`child`/`grandchild` process tree. A separate zero-quota real CLI probe in a disposable read-only container (mounting only `auth.json` read-only) verified that interactive `cursor-agent -f --trust --model nonexistent-model-xyz-probe` (with and without a prompt argument) exits cleanly with code `1` in `1.77s–3.10s`, proving `cursor-guard`'s exit latch catches real interactive model-unavailable startup failures (mid-session quota/429 behavior remains unverified until encountered). The same probe confirmed Cursor CLI encodes effort in explicit model slugs (`-low`/`-medium`/`-high`/`-xhigh`/`-max`; `composer-2.5` has no effort variants) and that `--print --output-format stream-json` timed out (`15s`–`21s`) on an invalid model slug, so `--print` invocations must use an explicit timeout. Read-only inspection of the live container also showed `gc analyze reliability` reports `missing_model: 28/28` and interactive `.jsonl` transcripts omit tokens, while `/home/factory/.cursor/ai-tracking/ai-code-tracking.db` (`ai_code_hashes`) already records CLI-side `model = "composer-2.5"` for all 6 file-editing worker sessions across the three live runs. The [worker-only checkpoint](docs/evidence/2026-12-07-worker-guard/README.md) pins the exact guard, patch and rendered launcher. Independent review accepted them for **rollout preparation**; the evidence-index finding is addressed. The [runbook](PILOT_RUNBOOK.md#worker-only-guard-stop-recover-or-roll-back) now covers session stop, abandoned reservations and paired rollback. This offline checkpoint changed neither production launcher nor provider. The opt-in source package and its disposable rehearsal are tracked in the [package checkpoint](docs/evidence/2026-12-08-worker-guard-package/README.md). Do not install the source image on the live city: it would change the baked gate helper and prompt template. The [exact image-pair procedure](docs/evidence/2026-12-08-worker-guard-package/exact-rollout.md) preserves both and restores the actually installed launcher on rollback; the prior image alone cannot. The approved [December 8 installation](docs/evidence/2026-12-08-worker-guard-package/suspended-installation.md) used that exact pair. HTTP 200, four doctor checks and the prior completed run passed, with no model calls. That installation ended suspended; it was superseded by the clean replacement.

Planner/classifier/context-pack integration, broader batch acceptance, per-role model attribution and PR delivery also remain open; local review is not PR delivery.

## Optional: review a completed pilot without rerunning it

The shadow reviewer is not a factory role or an acceptance gate. Build a static packet from the task, the base-to-candidate `git diff`, and the source and tests at the recorded candidate commit. Leave out gate results, oracle cases, and author conversations.

Use the running city's image in a disposable `docker run --rm --read-only` container on Docker's default bridge, **not** `docker compose exec` inside the city. Start in an empty `/review` directory; give the CLI temporary storage for `/tmp` and `/home/factory`, and cover `/opt/factory` and `/usr/local/bin` with empty read-only tmpfs mounts to hide the baked-in factory files and tools. Mount only the packet and the existing CLI login file read-only. Take the image and the login volume from the one running `city` container, as the block in [Plan a batch](PILOT_RUNBOOK.md#plan-a-batch) does, and stop if there is not exactly one of each. The login mount is `type=volume,source="$LOGIN",volume-subpath=.config/cursor/auth.json,target=/home/factory/.config/cursor/auth.json,readonly,volume-nocopy`. Do not mount `city-data`, the whole home volume, or the Docker socket.

Bypass the city's startup command and invoke `/opt/cursor-agent/cursor-agent --print --mode ask --model composer-2.5 --output-format stream-json --trust` with the packet text as the prompt, without resuming a session. Keep the result separate from the gates. The first review of `326331e` reported no findings and emitted no tool-call events; the CLI reported Composer 2.5 and token usage, not a billed cost.
