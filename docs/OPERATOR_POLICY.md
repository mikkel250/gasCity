# Live factory staging and backup policy

**Owner policy (December 2026).** Standard flow: **stage on a clone → verify → then roll out to live.** This document complements procedure-specific runbooks (guard exact rollout, Option C migration, `config-pair.py` backups). It does **not** release dispatch or replace merge-vs-rollout separation in `AGENTS.md`.

Private backup trees live under `~/.local/state/gascity/` (`umask 077`). Never commit archives, `city-home` contents, or `config-pair` preimage files to Git.

## Definitions

| Term | Meaning |
|------|---------|
| **Live** | Compose project `gascity-factory` (default), volumes `gascity-factory_city-data` and `gascity-factory_city-home`. |
| **Staging clone** | Separate Compose project (default name `gascity-factory-staging`) with **copied** volume data taken while live is stopped, used to rehearse maintenance writes without touching live mounts. |
| **Maintenance write** | Any operation that mutates live `city-data` or `city-home`, recreates the live controller with different image/config than the approved baseline, runs `config-pair.py` `install`/`recover`/`rollback` on live data, or replaces live root-owned factory files. Read-only stopped preflight is **not** a maintenance write. |
| **Snapshot** | Timestamped directory under `~/.local/state/gascity/backups/<timestamp>/` with `manifest.json` and optional volume archives. |

Procedure-specific **narrow** backups (for example `config-pair.py backup` on five managed city files) remain **required** where the runbook says so, in addition to this policy.

## Upgrade strategy — replacement first

For significant changes to the runtime, persistent layout, verification contracts or host, prefer a clean replacement built from reviewed, pinned inputs in a separate project with fresh storage. Verify it with dispatch suspended before considering cutover. Keep the original factory and its volumes intact. Use an already rehearsed in-place procedure instead when the change is narrow and reversible and that route has lower risk and recovery cost.

Decide what must survive before planning an import. Disposable pilot history need not move. Rebuild configuration from approved source, reconcile intentional local differences, and provision credentials separately. Preserve any required Git refs and objects, including local-only commits. If retaining workflow history, verify Beads records and relationships together with corresponding run manifests, dispatch records, gate artifacts and referenced Git state. Do not copy old configuration over new defaults or treat copied files alone as verified history.

Keep one authoritative factory. Freeze intake, drain or explicitly resolve queued and active work, reconcile ambiguous launches and incidents, and verify the old factory stopped at a recorded boundary. Suspension alone does not stop active workers. If importing state, verify the final import at that boundary before switching over; never replay work automatically. Cutover requires explicit Tier C approval; dispatch release is separate. Keep the old factory stopped. Before new authoritative writes, reversal may use the verified old boundary under an approved procedure. After new writes, stop and reconcile divergence under an approved recovery plan before switching back.

Rules 1–3, required backups and approval tiers still apply. Clean-volume qualification does not prove a change to existing volumes, an import, or archive recovery. Qualify the actual host and procedure. Retiring old storage requires separate approval.

## Rule 1 — Snapshot before any live maintenance write

1. **Freeze live:** Factory controller **stopped** (`docker compose stop` with grace). Persisted native suspension must still be `true` when the city is guarded. No open workflows, ambiguous dispatch, or guard latch you have not reconciled (see `PILOT_RUNBOOK.md`).
2. **Exclusivity:** During the snapshot window, do not start or recreate any live controller or other container that uses live `city-data` or `city-home`. The helper rejects active named-volume users and direct bind mounts that overlap either volume’s mountpoint. It also verifies the backing storage of other active named mounts. It refuses nonstandard or uninspectable backing, including local-driver bind volumes whose alternate name could hide a shared directory. Exited containers do not count as active users. These checks are not a Docker lock; serialize operator work throughout the window.
3. **Record preimage** in `manifest.json` (helper writes this):
   - UTC timestamp and private backup directory, Docker context, Compose project and service
   - Full container ID of the one stopped, non-one-shot `city` controller, stopped state (`StartedAt` / `FinishedAt`), and full image ID
   - Data and home volume names, driver, scope, creation time, mountpoint and labels. The helper checks both actual controller mounts and supports only ordinary local named volumes, not driver-backed or bind-backed aliases. Docker Engine does not provide a separate ID for these named volumes.
4. **Archive (recommended):** `city-data.tar.gz` plus `city-home.tar.gz` when maintenance might affect login or supervisor registry. The manifest records archive hashes, the archive image ID, and whether home was excluded. Cursor re-login may be required after a data-only restore.
5. **Stop** if the helper exits nonzero or does not publish `manifest.json`. A partial archive or clone is not a backup. Keep failed evidence private and investigate before trying again with a new backup directory or clone destination.

Helper (from repo root, with `ARCHIVE_IMAGE_ID` set to the inspected **local** full `sha256:…` ID of the rehearsed GNU tar image):

```sh
bash infra/operator/volume-snapshot.sh --context desktop-linux --project gascity-factory \
  --archive-image "$ARCHIVE_IMAGE_ID"
```

If an exited helper has the project/service labels but no Compose one-off label, inspect it before retrying. Pass `--allow-exited-helper FULL_CONTAINER_ID` once per verified helper on both the snapshot and clone commands. The helper refuses unaccounted-for IDs, running helpers, and Compose controllers listed as helpers. A listed helper can have writable mounts only on distinct ordinary local scratch volumes with 64-hex names; writable binds and volume aliases are refused. It rechecks the listed helpers and records their IDs and stopped states in the manifest. Do not remove or relabel containers to pass the check.

The helper never pulls images or starts the factory. It runs GNU tar in isolated jobs with no network, a read-only source and no host bind mount. Archive and clone preserve numeric owners, POSIX modes, modification times, symlinks, hard links, POSIX ACLs and `user.*` extended attributes; this is not a raw disk snapshot. Treat tar warnings as failures. The snapshot helper requires host `timeout`, including in manifest-only mode. Each Docker attach gets 30 minutes; other Docker requests each get 15 seconds, with a further two seconds for forced termination. On cancellation the helper interrupts the attach and attempts removal by the owned job ID. A timed-out or interrupted attach does not prove the container stopped. If removal cannot be verified, inspect the reported job ID before retrying. Set `--archive-home` to include home, or `--skip-archive` for a manifest without tarballs (no image needed unless cloning). `--backup-dir` must name a new directory under an existing private parent; the default creates a timestamped directory under `~/.local/state/gascity/backups/`.

GNU tar cannot save Unix socket endpoints. If stopped `city-home` contains a stale Cursor worker socket, verify the exact path in a read-only check and pass `--omit-home-worker-socket .cursor/projects/PROJECT/worker.sock` once per verified socket. Use paths relative to `city-home`, not globs. The helper refuses nonexistent paths, symlinks (including symlinked parents), and anything that is not a Unix socket. The manifest lists the omitted paths under `omitted_home_worker_sockets`. This does not change the source or exempt unlisted sockets, other warnings, or any path in `city-data`. A restored copy leaves those paths free for a process to bind; the snapshot does not verify Cursor login or worker startup.

**Restore from snapshot (disaster recovery on live volume names):** Only in an approved recovery window. Stop live controller, verify no volume users, recreate volumes or remove and restore from tarball using the same `manifest.json` volume names, then recreate container per the **image ID recorded in the manifest**, not `latest`. Run the [restore drill](#rule-3--restore-drill) before trusting production. Cross-host restore has not been project-verified; treat as same-machine recovery until tested.

## Rule 2 — Clone first; live apply only after staging success

For any **new** maintenance procedure (first time this repo procedure touches **existing** live volumes):

1. Complete **Rule 1** on live (snapshot only; live still stopped).
2. **Clone `city-data`** (and `city-home` if the procedure mounts or depends on it) into new staging volumes. Set `STAGING_PROJECT` to the verified staging project name (`gascity-factory-staging` if unused). If either destination exists, choose a fresh project; do not remove it to make this command pass. Record the chosen name and clone manifest path together. The example copies both volumes without archiving again; it does not replace Rule 1 or a narrow procedure-specific backup. If the Rule 1 backup included home, repeat its verified socket omissions for the home clone and compare the lists in both manifests. After a data-only Rule 1 backup, independently verify any home socket omissions before cloning and check that the clone manifest records that list.

```sh
bash infra/operator/volume-snapshot.sh --context desktop-linux --project gascity-factory \
  --archive-image "$ARCHIVE_IMAGE_ID" --skip-archive \
  --clone-data-to "${STAGING_PROJECT:?set the verified staging project}_city-data" \
  --clone-home-to "${STAGING_PROJECT}_city-home"
```

3. **Run the full maintenance procedure on staging** using the same image IDs and runbook commands. Use `-p "$STAGING_PROJECT"` with the [staging Compose override](../infra/operator/compose-staging.yaml) and the procedure-specific overrides. Resolve the config and match both volume names and identities to the clone manifest before any write. Success means the runbook checks pass, required suspension holds, and the postcheck shows no drift.
4. **First live apply** of that procedure: only after step 3 succeeded once. Repeat **Rule 1** immediately before live writes (new timestamp directory). Live steps must match the staging recipe; do not improvise.

Repeat operations of an **already-proven** procedure still require **Rule 1** each time; clone rehearsal is required again only when the procedure, image pair, or managed file set changes materially.

`pilot-run launch` and dispatch release are **not** part of maintenance staging unless the owner explicitly expands the window.

## Rule 3 — Restore drill

**Cadence:** At least quarterly, and **mandatory** before the first live maintenance apply of a new procedure class.

**Where:** A fresh staging project only. Keep Rule 2’s direct clone for maintenance staging; starting that clone does not test archive recovery.

1. Select a snapshot with a data archive. Compare the SHA-256 of the data archive and any home archive listed in `manifest.json` with their `archive_sha256` values. Stop if an expected file or hash is missing or does not match. Set `STAGING_PROJECT` to an unused staging project and restore the verified archives into fresh, empty staging volumes. Preserve numeric owners, modes, timestamps, links, ACLs and `user.*` extended attributes. If the snapshot omitted home, use an empty staging home volume and record that home was not recovered. Record both staging volume identities. Verify neither volume is shared with live or has active users, and apply the procedure’s stopped checks, including persisted suspension, before starting the controller.
2. Set `GC_WORKER_GUARD_IMAGE` to the rehearsed full local `sha256:` image ID that matches the restored config. Verify the ID with `docker --context desktop-linux image inspect`. From the repo root, resolve the config in Bash. Add any procedure-specific overrides, such as the guarded healthcheck, before rendering:

```bash
export GC_WORKER_GUARD_IMAGE
staging=(docker --context desktop-linux compose --env-file /dev/null
  -p "${STAGING_PROJECT:?set the verified staging project}"
  -f compose.yaml -f infra/operator/compose-staging.yaml
  -f infra/worker-guard-exact/compose.yaml)
"${staging[@]}" config
```

3. Require the exact image, no `build`, `pull_policy: never`, `network_mode: none`, no published ports, and only the two verified staging mounts. Then run `"${staging[@]}" create --no-build --pull never --no-recreate city`. Do not use `up`. Require exactly one controller and record its full ID as `STAGING_CID`. Inspect it before start: require the `created` state, the exact `.Image` ID, the expected service settings, and only the verified staging data and home mounts at `/factory` and `/home/factory`. Require `.HostConfig.NetworkMode == "none"`, no `.HostConfig.PortBindings` (absent, null or empty), and `.HostConfig.PublishAllPorts == false`. If any check fails, do not start it. Recheck that both volumes have no active users.
4. Start only the inspected ID with `docker --context desktop-linux start "$STAGING_CID"`. Require Docker health within 180 seconds before running the commands below. Check at least one **closed pass** run under `/factory/pilot-runs/` (select `RUN_ID` from the census or prior evidence). Do not launch model work.

```bash
docker --context desktop-linux exec -w /factory/city "$STAGING_CID" \
  gc doctor --check config-valid,config-refs,config-semantics,controller
docker --context desktop-linux exec -w /factory/city "$STAGING_CID" pilot-run status "$RUN_ID"
```

5. On success or failure, stop that same container if it started (`docker --context desktop-linux stop --timeout 45 "$STAGING_CID"`) and verify that both staging volumes have no active users. Record results in `~/.local/state/gascity/backups/<timestamp>/restore-drill.json` (`ok`, snapshot manifest path, verified archive hashes, staging project and volume identities, image ID, doctor exit, run ID checked).

If the drill fails, fix the snapshot or restore procedure before any live maintenance.

To rehearse the backup plumbing without any factory volumes or model work, run `bash infra/tests/rehearse-volume-snapshot.sh "$FIXTURE_IMAGE_ID"` with a full local image ID. The rehearsal image needs `/usr/bin/python3` for fixture creation and comparison, in addition to the snapshot helper’s GNU tar requirements. The rehearsal archives disposable data and home volumes, clones them, restores both archives into separate empty volumes, and compares contents and metadata. It retains the volumes and reports their ownership labels. This does not replace the staging drill above.

## Agent autonomy (standing tiers)

These tiers sit under `AGENTS.md` human-control rules. They do **not** authorize paid overages, dispatch release, or `docker compose down --volumes` on live.

| Tier | Scope | Owner approval |
|------|--------|----------------|
| **A** | Repo edits, `infra/tests/*` disposable rehearsals, read-only stopped preflight, Rule 1 snapshot while live already stopped | None |
| **B** | Full maintenance procedure on **staging clone** after offline rehearsal + stopped preflight; restore drills on staging; write `restore-drill.json` | None; report evidence paths |
| **C** | First live apply of a new procedure class; replacement cutover; any live maintenance without a current snapshot; restore onto **live** volume names; dispatch release; provider/model/profile changes on live city | Explicit per window |

**Reporting:** For Tier A/B, omit repetitive “not installed” disclaimers on read-only preflight. State pass/fail, evidence directory, and blockers. For Tier C, state any unresolved approval detail.

### Tier C approval in chat

A direct instruction from the owner, such as “Go ahead with the Tier C installation,” is explicit approval when the conversation and the approved procedure identify one exact target, procedure and scope. The owner need not repeat details already established or fill out a form. A question, example, handoff or approval for an earlier window is not a go-ahead.

- **Window:** Use the owner's stated window or a window already agreed in the conversation. If none is stated or agreed, the [exact suspended Option C and `composer-pilot-v1` installation](plans/2026-12-13-suspended-profile-live-operations-plan.md#target-and-approvals) has one default: 60 minutes from receipt of the go-ahead, with the final 20 minutes reserved for rollback and safe stop. Do not restart the clock after preflight or reuse an expired approval. Do not infer this default for other procedures.
- **Operator:** A go-ahead addressed to the active host session designates it as the direct supervisor unless the owner names a different session. Verify the supervising session and record its actual provider and model. The owner may pick any available model on an approved route. A delegate or different session cannot take over on the same approval.
- **Before live writes:** Record the approval, exact target and scope, operator, and window start, end, timezone and rollback cutoff in the private evidence. State what will run; do not ask for a second confirmation if all details are resolved. Ask only for missing or ambiguous details. Stop on a baseline mismatch, missed window, insufficient time or any failed gate. Staging, snapshots, suspension and procedure-specific acceptance and rollback checks still apply. Installation approval does not release dispatch or authorize restoration onto live volumes or other excluded actions.

## Related documents

- `PILOT_RUNBOOK.md` — workload commands, suspended migration, stopped preflight
- `docs/evidence/2026-12-08-worker-guard-package/exact-rollout.md` — paired image recreation (narrow config backup)
- `infra/operator/live-stopped-preflight-run.sh` — Step 1 observe-only live checks
- `FACTORY_SETUP.md` — volume layout and preserve-state warnings