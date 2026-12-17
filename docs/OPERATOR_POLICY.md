# Factory backup and restore policy

**Owner policy, December 17, 2026.** The factory is greenfield and its data is disposable. Agents may stop, rebuild, recreate, replace, migrate or reset any `gascity-factory*` Compose project and its volumes without asking. The one requirement is a restorable snapshot before any destructive change. Owner hard stops are listed in [`AGENTS.md`](../AGENTS.md#hard-stops-ask-the-owner-first).

This replaces the earlier Rules 1–3 (snapshot, staging clone, restore drill), Tier C approval windows, and replacement-first cutover gates. That text is in Git history at commit `053a344` if you need its technical detail. It is not a procedure to follow.

Backups live under `~/.local/state/gascity/backups/` (`umask 077`). Never commit archives, `city-home` contents or credentials to Git. Don't delete backups without owner approval.

## Snapshot before destructive changes

"Destructive" means deleting, resetting or restoring over a factory volume, or an in-place migration that rewrites its data. Starting, stopping, rebuilding images and recreating containers on the same volumes are not destructive and need no snapshot.

1. Stop the controller: `docker --context desktop-linux compose -p PROJECT stop`.
2. Run the helper from the repo root. Any local factory image works as the tar image; it ships GNU tar.

```sh
# Set LOCAL_FACTORY_IMAGE to an installed factory image tag or ID.
ARCHIVE_IMAGE_ID=$(docker --context desktop-linux image inspect --format '{{.Id}}' "$LOCAL_FACTORY_IMAGE") &&
bash infra/operator/volume-snapshot.sh --context desktop-linux --project PROJECT \
  --archive-image "$ARCHIVE_IMAGE_ID" --archive-home
```

3. Check that the new directory has `manifest.json` plus `city-data.tar.gz` and `city-home.tar.gz`, and that their SHA-256 hashes match `archive_sha256` in the manifest. That's the backup. Carry on.

**Common snags:**

- GNU tar can't archive Unix sockets. If the helper reports a stale Cursor `worker.sock` in `city-home`, rerun with `--omit-home-worker-socket .cursor/projects/PROJECT/worker.sock`, once per socket.
- The helper refuses exited helper containers it can't account for. Pass `--allow-exited-helper FULL_ID` for leftover one-shot jobs, or remove containers you created that you no longer need.
- If the helper still refuses or Docker or tar fails, stop and resolve the error before retrying. A partial archive or a manual archive with a sidecar checksum is not a verified snapshot. Do not make destructive changes without both complete archives and a valid helper manifest containing their matching hashes and the controller image ID.

## Restore

1. Stop any controller using the target volumes.
2. From the repo root, set `BACKUP_DIR` to the verified snapshot, `RESTORE_PROJECT` to an unused Compose project name, and `ARCHIVE_IMAGE_ID` to a local GNU tar image as above. Verify both hashes, then restore both volumes and start the recorded controller image. Run the block as a unit; a failure must not start the controller. If a restore fails, retry with a different unused project name.

```sh
(
  set -eu
  : "${BACKUP_DIR:?}" "${RESTORE_PROJECT:?}" "${ARCHIVE_IMAGE_ID:?}"
  sums=$(jq -er '.archive_sha256 | [.data, .home] |
    select(all(.[]; type == "string" and test("^[0-9a-f]{64}$"))) |
    "\(.[0])  city-data.tar.gz\n\(.[1])  city-home.tar.gz"' "$BACKUP_DIR/manifest.json")
  (cd "$BACKUP_DIR" && printf '%s\n' "$sums" | shasum -a 256 -c -)
  image=$(jq -er '.controller_image | select(test("^sha256:[0-9a-f]{64}$"))' "$BACKUP_DIR/manifest.json")
  docker --context desktop-linux image inspect "$image" >/dev/null
  export GASCITY_FACTORY_IMAGE="$image"
  compose() { docker --context desktop-linux compose -p "$RESTORE_PROJECT" -f compose.yaml -f infra/compose-qualified.yaml "$@"; }
  existing=$(compose ps --all --quiet)
  volumes=$(docker --context desktop-linux volume ls --format '{{.Name}}')
  test -z "$existing"
  for role in data home; do
    if printf '%s\n' "$volumes" | grep -Fxq "${RESTORE_PROJECT}_city-$role"; then exit 1; fi
  done
  for role in data home; do
    docker --context desktop-linux volume create \
      --label "com.docker.compose.project=$RESTORE_PROJECT" \
      --label "com.docker.compose.volume=city-$role" "${RESTORE_PROJECT}_city-$role"
    docker --context desktop-linux run --rm -i --network none --user 0:0 \
      --mount "type=volume,source=${RESTORE_PROJECT}_city-$role,target=/tree,volume-nocopy" \
      "$ARCHIVE_IMAGE_ID" tar --extract --gzip --file=- --directory=/tree --numeric-owner --same-owner \
      --same-permissions --acls --xattrs '--xattrs-include=user.*' < "$BACKUP_DIR/city-$role.tar.gz"
  done
  compose up --no-build --pull never -d --wait city
  compose exec -T -w /factory/city city gc doctor --check config-valid,config-refs,config-semantics,controller
)
```

A same-host archive restore was verified on December 15 (`docs/handoffs/2026-12-15-rule3-archive-recovery-passed.md`). Cross-host restore hasn't been tested; if the factory moves hosts, test it then.

## Upgrades

Pick the simplest route that works:

- **Fresh volumes:** use the [qualified Option C and profile route](../PILOT_RUNBOOK.md#option-c-and-composer-profile-fresh-volumes), including its pre-dispatch image, gate and guard checks. Carry the Cursor login over (see `AGENTS.md`); pilot history does not need to move.
- **In place:** snapshot, then apply the change to the existing volumes.

Verify with container health, the four `gc doctor` checks and a passing pilot run. No staging clone, restore drill, approval window or cutover approval is required. Replace the current designation in `FACTORY_SETUP.md` when the replacement qualifies. Before deleting any factory volume, including unwanted rehearsal volumes, verify a snapshot of the affected volumes for each project.

## Existing backups

- `20261214T203329Z`: full data and home archives of `gascity-factory` on the guarded image `sha256:da1706de…`. This is the current restore point for the original factory.
- Other directories under `~/.local/state/gascity/backups/` are older or metadata-only snapshots.
