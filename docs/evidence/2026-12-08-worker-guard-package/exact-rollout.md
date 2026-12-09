# Exact image pair: suspended installation and rollback procedure

**The exact candidate was [installed with dispatch suspended](suspended-installation.md).** The procedure below does not authorize a later maintenance change or dispatch release. See [the package checkpoint](README.md) for why neither the source-built opt-in target nor the original live image alone is appropriate.

## Artifacts and scope

- [`build-images.sh`](../../../infra/worker-guard-exact/build-images.sh) builds on the pinned local prior live image (`sha256:222014217b6aebfa6cbabfb6c4d6f642e8da985cbfa5c007dfad41ca6eec169d`, Linux ARM64). No live containers or volumes enter the build. It reverses the reviewed native-cook patch from the archived rendered launcher, verifies the original `261bd808…` preimage, reapplies the patch and compares the reviewed `85bcbb6c…` result byte-for-byte. Do not substitute today's `infra/pilot-workflow/pilot-run`.
- The rollback image adds exactly the launcher (`root:root 0755`) to the prior image. The candidate adds exactly the reviewed launcher and `cursor-guard` (`root:root 0755`) to rollback. All inherited image config and layers are preserved. In particular the baked template, gate helper, CLI and command symlinks are unchanged. No seed or bootstrap entrypoint changes are bundled. This pair is **only** for an existing bootstrapped city; unlike the fresh source-image target, its unchanged entrypoint does not police pairing. The stopped-controller pairing check below is mandatory before starting either image.
- [`config-pair.py`](../../../infra/worker-guard-exact/config-pair.py) requires persisted native city suspension and complete bootstrap. It stages a one-line provider edit or the exact saved config on the **same filesystem** and atomically replaces `city.toml`, verifying bytes and uid/gid/mode/mtime. It rejects wrong-order invocation or unexpected drift. It does not alter the seed, suspension state, or guard incident history.
- [`compose.yaml` override](../../../infra/worker-guard-exact/compose.yaml) removes `build`, sets `pull_policy: never` and requires an exact local image ID. It leaves the existing Compose volumes and service settings intact. Keep using this override for later recreation; plain `docker compose up`, even with `--no-build`, can select the wrong image. For candidate starts after pairing, also pass [`compose-guarded-health.yaml`](../../../infra/worker-guard-exact/compose-guarded-health.yaml) so the service stays unhealthy until `cursor-guard` is the resolved provider command. Rollback recreation omits that file. The reviewed smoke/recovery suites remain the evidence for native cook and guard behavior; the exact-pair rehearsal tests the upgrade and reversion boundary, not a new guard diagnosis.

## Reproduce the offline rehearsal

From the repository root, run `shasum -a 256 -c docs/evidence/2026-12-08-worker-guard-package/exact-sources.sha256`, then `bash infra/tests/rehearse-worker-guard-exact.sh`. The harness has no target arguments; it generates a separate Compose project, fake CLI mounts, two new volumes and `network_mode: none`. It creates one completed run on those volumes before suspension, then uses the same volumes for the candidate and rollback. It never resumes the city after suspension. The recorded image IDs and results are in [exact-verification.json](exact-verification.json). Rebuilds are content-verified, but use the actual rehearsed local IDs for an approved maintenance window; do not substitute a rebuild without verifying it.

## Maintenance procedure — only after separate explicit approval

1. **Verify target and quiesce.** Use a verified Docker context and `gascity-factory`/`city`. Match the image, installed launcher, gate, template, real CLI, symlinks and `/factory/city/city.toml` metadata (including no extended attributes or additional hardlinks) to [the exact evidence](exact-verification.json) for the current state, including the [live installation record](suspended-installation.md) if guarded. Recheck `gascity-factory_city-data` at `/factory` and `gascity-factory_city-home` at `/home/factory` against the captured mount identities, the current container ID, and unchanged service settings. Verify both rehearsed image IDs are available locally; a mutable tag is not acceptance. Freeze all operator launches/resumes and follow [Stop and verify](../../../PILOT_RUNBOOK.md#worker-only-guard-stop-recover-or-roll-back). Require no open workflow, ambiguous dispatch, active/sleeping model session that could restart, live worker/descendant, unresolved `inflight` or `hold`. Capture the complete resolved Cursor provider, known completed run/root and artifacts, and the existing incident-history file manifest (or explicit absence). Verify native suspension persisted; do not rely on Compose stopping alone. No live Cursor command is needed, including account commands.
2. **Stop first; take a private preimage.** Stop the exact current Compose service with its 45-second grace period. Verify it exited and nothing else is running against either volume. Set `CITY_CID` to that stopped container id for the pairing checks below; it must show `State.Running=false`, and no running container may still mount `DATA`. Reconfirm the two volume identities (do not create a replacement). Off-container, use a unique private directory (`umask 077`, directory `0700`). Preserve the installed launcher and its metadata. Check the installed launcher's hash and metadata against the launcher in the exact candidate image (`85bcbb6c…`) if guarded, or against the recorded installed stock launcher (`261bd808…`) if stock. Separately verify the launcher in the exact rollback image against the reviewed stock hash and metadata (`261bd808…`, `root:root 0755`).

   Record the installed config checksum and metadata. Use the path below for the verified config state to create a private copy of the **stock** preimage on independent persistent storage, not just in the stopped container or `/factory`. The backup includes config bytes; do not save it in Git, print it, or copy credentials. If the config embeds a secret or the live preimage has drifted, stop and resolve that separately; never back up the whole container or home directory.
3. **Pair, create, inspect, then start.** The one-shot administrative job can use the exact rollback/candidate image with `--network none` and only the preverified data volume, no entrypoint that can start GC and no home mount. From the repository root, the pairing interface is:

   ```bash
   # In a dedicated Bash shell, set DATA to the existing verified data volume,
   # BACKUP to an unused private file, and ROLLBACK/CANDIDATE to rehearsed IDs.
   set -euo pipefail
   umask 077
   require_pair_host() {
       [[ -n "${CITY_CID:-}" ]] || { echo 'CITY_CID is required' >&2; exit 1; }
       [[ -n "${DATA:-}" ]] || { echo 'DATA is required' >&2; exit 1; }
       local running
       running=$(docker inspect -f '{{.State.Running}}' "$CITY_CID" 2>/dev/null) ||
           { echo 'CITY_CID is not a container' >&2; exit 1; }
       [[ "$running" == "false" ]] || { echo 'controller is still running' >&2; exit 1; }
       local users
       users=$(docker ps -q --filter "volume=$DATA") ||
           { echo 'cannot confirm data volume is unused' >&2; exit 1; }
       [[ -z "$users" ]] || { echo 'volume is still in use by a running container' >&2; exit 1; }
   }
   pair_job() {
       local image=$1 action=$2
       case "$action" in
           backup|install|rollback) require_pair_host ;;
       esac
       docker run --rm -i --init --network none --cap-drop ALL --security-opt no-new-privileges:true \
           --log-driver none \
           --mount "type=volume,source=$DATA,target=/factory,volume-nocopy" \
           --entrypoint /usr/bin/timeout "$image" -k 2 20 python3 \
           -c "$(<infra/worker-guard-exact/config-pair.py)" "$action"
   }
   ```

   Stop on any nonzero result. Use only the path that matches the verified config state:

   **Stock config:** Take and verify the stock backup.

   ```bash
   (set -o noclobber; pair_job "$ROLLBACK" backup </dev/null > "$BACKUP")
   pair_job "$ROLLBACK" verify-stock < "$BACKUP"
   ```

   Compare the verification checksum and metadata to those recorded in step 2. If rolling back, go to step 5 without running `install`. Otherwise pair the stock config with the candidate:

   ```bash
   pair_job "$ROLLBACK" install < "$BACKUP"
   pair_job "$CANDIDATE" verify-guarded < "$BACKUP"
   ```

   **Already guarded:** `backup` and `verify-stock` reject guarded bytes. Set `STOCK_BACKUP` to the private stock config backup saved [before installation](suspended-installation.md). Stop if it is missing. Copy it into the new private file and verify that the installed config is the exact guarded form of that backup, with matching metadata:

   ```bash
   [[ -f "$STOCK_BACKUP" ]]
   (set -o noclobber; cat < "$STOCK_BACKUP" > "$BACKUP")
   pair_job "$CANDIDATE" verify-guarded < "$BACKUP"
   ```

   Compare the verification checksum and metadata to those recorded in step 2. For rollback, go directly to step 5. For guarded recreation, continue without running `install` or editing the config.

   Use the resolved Compose configuration to verify the exact service settings and existing volume names **before** recreating. With `GC_WORKER_GUARD_IMAGE` set to the exact candidate ID, use `docker compose -p gascity-factory -f compose.yaml -f infra/worker-guard-exact/compose.yaml -f infra/worker-guard-exact/compose-guarded-health.yaml create --no-build --pull never --force-recreate city`. This replaces the stopped container, but does not start the controller. Inspect the sole selected container: `created` state, exact `.Image`, bootstrap command/user/init, expected security/health/network settings and two existing volumes only. Recheck config pairing with `pair_job "$CANDIDATE" verify-guarded < "$BACKUP"` and confirm suspension before starting this inspected container with the same Compose selection and `start city`. Never use `up` for the replacement step. If inspection or pairing fails, leave the container stopped.
4. **Accept while still suspended.** Expect HTTP 200; run `gc doctor --check config-valid,config-refs,config-semantics,controller`. Compare the full resolved Cursor provider to the one recorded in step 1. On installation, only `command` should change; on guarded recreation, the provider should be unchanged. Confirm that packaged file hashes, owners and modes match and that CLI/launcher symlinks still resolve to their original targets. Compare the original completed `pilot-run status RUN_ID` and `pilot-run wait RUN_ID --timeout 10s` against the recorded run/root and artifacts, check incident history and mounts, and confirm no new worker startups, live descendants, or changes to session or workflow intake for at least one normal reconcile interval (35s in the rehearsal). Keep the city suspended. Do not dispatch or run a live smoke test.
5. **Rollback if needed, without bypassing work or incidents.** Maintain the same freeze and re-verify native suspension, closed workflows/sessions, stopped process trees, and no unresolved latch. Stop the candidate if it is running and verify no live controller remains. If the config is guarded, run `pair_job "$ROLLBACK" rollback < "$BACKUP"`; the script will not overwrite drift. If the config is already stock, skip `rollback`. In both cases, run `pair_job "$ROLLBACK" verify-stock < "$BACKUP"` before recreating. Do not remove or trim guard incident history. Recreate and inspect with `GC_WORKER_GUARD_IMAGE` set to **the exact rollback image ID**, not the prior image ID. Before `start`, confirm restored config bytes/metadata and the reviewed `261bd808…` launcher in the rollback image. Repeat step 4 against the original provider and file list (guard absent), with history compared to immediately before rollback. Leave suspended; any mismatch or failed recovery means do not start or release dispatch. Never remove the volumes, retag the default image, switch provider, or open an external PR as part of this procedure.

A maintenance-window preflight and owner go-ahead are required even after the disposable rehearsal passes. Runtime effects of real mid-session quota/429 and abandoned-reservation repair are separate open questions. Dispatch release is a separate approval, not implied by installing suspended.
