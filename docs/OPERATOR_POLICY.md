# Factory backup and restore policy

**Owner policy, December 17, 2026.** The factory is greenfield and its data is disposable. Agents may stop, rebuild, recreate, replace, migrate or reset any `gascity-factory*` Compose project and its volumes without asking. The one requirement is a restorable snapshot before any destructive change. Owner hard stops are listed in [`AGENTS.md`](../AGENTS.md#hard-stops-ask-the-owner-first).

This replaces the earlier Rules 1–3 (snapshot, staging clone, restore drill), Tier C approval windows, and replacement-first cutover gates. That text is in Git history at commit `053a344` if you need its technical detail. It is not a procedure to follow.

Backups live under `~/.local/state/gascity/backups/` (`umask 077`). Never commit archives, `city-home` contents or credentials to Git. Don't delete backups without owner approval.

## Snapshot before destructive changes

"Destructive" means deleting, resetting or restoring over a factory volume, or an in-place migration that rewrites its data. Starting, stopping, rebuilding images and recreating containers on the same volumes are not destructive and need no snapshot.

1. Stop the controller: `docker --context desktop-linux compose -p PROJECT stop`.
2. Run the helper from the repo root. Any local factory image works as the tar image; it ships GNU tar.

```sh
archive_image=$(docker --context desktop-linux compose -f compose.yaml config --images) &&
ARCHIVE_IMAGE_ID=$(docker --context desktop-linux image inspect --format '{{.Id}}' "$archive_image") &&
bash infra/operator/volume-snapshot.sh --context desktop-linux --project PROJECT \
  --archive-image "$ARCHIVE_IMAGE_ID" --archive-home
```

3. Check that the new directory has `manifest.json` plus `city-data.tar.gz` and `city-home.tar.gz`, and that their SHA-256 hashes match `archive_sha256` in the manifest. That's the backup. Carry on.

**Common snags:**

- GNU tar can't archive Unix sockets. If the helper reports a stale Cursor `worker.sock` in `city-home`, rerun with `--omit-home-worker-socket .cursor/projects/PROJECT/worker.sock`, once per socket.
- The helper refuses exited helper containers it can't account for. Pass `--allow-exited-helper FULL_ID` for leftover one-shot jobs, or remove containers you created that you no longer need.
- If the helper refuses for another reason that does not affect backup integrity, archive both stopped volumes directly. Set `PROJECT` to the exact stopped source and use the verified local `ARCHIVE_IMAGE_ID` from above. Run the block as a unit. If it fails or `manifest.json` is absent, reject the backup.

```sh
(
  set -eu
  umask 077
  : "${PROJECT:?Set PROJECT to the stopped source project}"
  : "${ARCHIVE_IMAGE_ID:?Set ARCHIVE_IMAGE_ID to the local tar image ID}"
  backup_root="$HOME/.local/state/gascity/backups"
  mkdir -p "$backup_root"
  BACKUP_DIR=$(mktemp -d "$backup_root/$(date -u +%Y%m%dT%H%M%SZ)-manual.XXXXXXXX")
  controller=$(docker --context desktop-linux compose -p "$PROJECT" ps --all --quiet city)
  test "$(docker --context desktop-linux inspect --format '{{.State.Status}}' "$controller")" = exited
  controller_image=$(docker --context desktop-linux inspect --format '{{.Image}}' "$controller")
  cd "$BACKUP_DIR"
  for role in data home; do
    volume="${PROJECT}_city-$role"
    docker --context desktop-linux volume inspect "$volume" >/dev/null
    users=$(docker --context desktop-linux ps --quiet --filter "volume=$volume") || exit 1
    if [ -n "$users" ]; then
      printf 'Volume still in use: %s\n' "$volume" >&2
      exit 1
    fi
    if ! docker --context desktop-linux run --rm --pull never --network none --user 0:0 \
        --mount "type=volume,source=$volume,target=/src,readonly,volume-nocopy" \
        "$ARCHIVE_IMAGE_ID" tar --create --gzip --file=- --numeric-owner --acls --xattrs \
        '--xattrs-include=user.*' -C /src . > "city-$role.tar.gz.partial"; then
      rm -f "city-$role.tar.gz.partial"
      exit 1
    fi
    tar -tzf "city-$role.tar.gz.partial" >/dev/null
    mv "city-$role.tar.gz.partial" "city-$role.tar.gz"
  done
  shasum -a 256 city-data.tar.gz city-home.tar.gz > SHA256SUMS
  shasum -a 256 -c SHA256SUMS
  jq -n --arg image "$controller_image" \
    --arg data "$(awk '$2 == "city-data.tar.gz" {print $1}' SHA256SUMS)" \
    --arg home "$(awk '$2 == "city-home.tar.gz" {print $1}' SHA256SUMS)" \
    '{controller_image:$image,archive_sha256:{data:$data,home:$home}}' > manifest.json.tmp
  mv manifest.json.tmp manifest.json
  printf 'Verified backup: %s\n' "$BACKUP_DIR"
)
```

Use the same restore steps below for these archives. The manifest hashes bind each archive to its role, and `controller_image` records the image to use for recreation.

### Back up retained rehearsal volumes

The Option C, pilot-profile and exact worker-guard rehearsals can leave anonymous volumes after removing their controllers. Back up each retained volume separately by its exact ID. Use the `data` and `home` IDs printed by the rehearsal, not the live volume names. Set `CONTEXT` to the Docker context used for that rehearsal, `ROLE` to `data` or `home`, `VOLUME` to the corresponding ID, and `ARCHIVE_IMAGE_ID` to the inspected local tar image ID from that context. Keep the rehearsal stopped until backup and cleanup are finished.

```sh
(
  set -eu
  umask 077
  : "${CONTEXT:?Set CONTEXT to the rehearsal Docker context}"
  : "${ARCHIVE_IMAGE_ID:?Set ARCHIVE_IMAGE_ID to the local tar image ID}"
  case ${ROLE:-} in data|home) ;; *) echo 'Set ROLE to data or home' >&2; exit 1 ;; esac
  : "${VOLUME:?Set VOLUME to the exact anonymous volume ID}"
  case $VOLUME in *[!0-9a-f]*) echo 'Expected a hex volume ID' >&2; exit 1 ;; esac
  test "${#VOLUME}" -eq 64
  docker --context "$CONTEXT" volume inspect "$VOLUME" >/dev/null
  users=$(docker --context "$CONTEXT" ps --quiet --filter "volume=$VOLUME") || exit 1
  if [ -n "$users" ]; then
    printf 'Volume still in use: %s\n' "$VOLUME" >&2
    exit 1
  fi
  backup_root="$HOME/.local/state/gascity/backups"
  mkdir -p "$backup_root"
  cd "$(mktemp -d "$backup_root/$(date -u +%Y%m%dT%H%M%SZ)-rehearsal.XXXXXXXX")"
  archive="city-$ROLE.tar.gz"
  if ! docker --context "$CONTEXT" run --rm --pull never --network none --user 0:0 \
      --mount "type=volume,source=$VOLUME,target=/src,readonly,volume-nocopy" \
      "$ARCHIVE_IMAGE_ID" tar --create --gzip --file=- --numeric-owner --acls --xattrs \
      '--xattrs-include=user.*' -C /src . > "$archive.partial"; then
    rm -f "$archive.partial"
    exit 1
  fi
  tar -tzf "$archive.partial" >/dev/null
  mv "$archive.partial" "$archive"
  hash=$(shasum -a 256 "$archive")
  jq -n --arg role "$ROLE" --arg volume "$VOLUME" --arg hash "${hash%% *}" \
    '{source_volumes:{($role):$volume},archive_sha256:{($role):$hash}}' > manifest.json.tmp
  hash=$(jq -er --arg role "$ROLE" '.archive_sha256[$role]' manifest.json.tmp)
  printf '%s  %s\n' "$hash" "$archive" | shasum -a 256 -c -
  mv manifest.json.tmp manifest.json
  printf 'Verified backup of %s: %s\n' "$VOLUME" "$PWD"
)
```

Delete only the volume whose ID matches `source_volumes` in its verified manifest. If the block fails, keep the volume. This is a single-volume archive: to recover it, verify its hash against the manifest and use the extraction command below for that role in an empty volume. Don't use rehearsal data to start the live factory.

## Restore a factory snapshot

1. Choose an unused Compose project so the original volumes survive until the restore checks out. Set `BACKUP_DIR` to the absolute path of the backup and `ARCHIVE_IMAGE_ID` to a local image with GNU tar (see the snapshot procedure above).
2. Verify both archive hashes against the manifest and extract both archives. Stop if this block fails; use a fresh project name for any retry.

   ```sh
   PROJECT=gascity-factory-restored  # Choose an unused project name.
   (
     set -eu
     : "${ARCHIVE_IMAGE_ID:?Set ARCHIVE_IMAGE_ID to the local tar image ID}"
     cd "${BACKUP_DIR:?Set BACKUP_DIR to the snapshot directory}"
     checksums=$(jq -er '.archive_sha256 | [.data, .home] | select(all(.[]; type == "string" and test("^[0-9a-f]{64}$"))) | "\(.[0])  city-data.tar.gz\n\(.[1])  city-home.tar.gz"' manifest.json)
     printf '%s\n' "$checksums" | shasum -a 256 -c -
     volumes=$(docker --context desktop-linux volume ls --format '{{.Name}}')
     for role in city-data city-home; do
       volume="${PROJECT}_${role}"
       if printf '%s\n' "$volumes" | grep -Fxq -- "$volume"; then
         printf 'Volume already exists: %s\n' "$volume" >&2
         exit 1
       fi
     done
     for role in city-data city-home; do
       volume="${PROJECT}_${role}"
       docker --context desktop-linux volume create \
         --label "com.docker.compose.project=$PROJECT" \
         --label "com.docker.compose.volume=$role" "$volume"
       docker --context desktop-linux run --rm -i --pull never --network none --user 0:0 \
         --mount "type=volume,source=$volume,target=/tree,volume-nocopy" "$ARCHIVE_IMAGE_ID" \
         tar --extract --gzip --file=- --directory=/tree --numeric-owner --same-owner \
         --same-permissions --acls --xattrs '--xattrs-include=user.*' < "$role.tar.gz"
     done
   )
   ```

3. From the checkout root, start the controller with the same `PROJECT`. The base `compose.yaml` mounts `${PROJECT}_city-data` at `/factory` and `${PROJECT}_city-home` at `/home/factory`; no volume override is needed. Use the local image recorded as `controller_image` unless you're deliberately moving to a newer image.

   ```sh
   image=$(jq -er '.controller_image | select(type == "string" and test("^sha256:[0-9a-f]{64}$"))' "$BACKUP_DIR/manifest.json") &&
     GASCITY_FACTORY_IMAGE="$image" \
     docker --context desktop-linux compose -p "$PROJECT" -f compose.yaml up -d --wait
   ```

   Check container health and run `gc doctor --check config-valid,config-refs,config-semantics,controller` in the restored city.

A same-host archive restore was verified on December 15 (`docs/handoffs/2026-12-15-rule3-archive-recovery-passed.md`). Cross-host restore hasn't been tested; if the factory moves hosts, test it then.

## Upgrades

Pick the simplest route that works:

- **Fresh volumes:** [load the qualified image](../FACTORY_SETUP.md#load-the-image-on-a-new-host) if needed, then start on new volumes with `docker compose -p NEW_PROJECT up -d --wait`. For a new image revision, first qualify it in rehearsal and select its exact local ID with `GASCITY_FACTORY_IMAGE`. Carry the Cursor login over (see `AGENTS.md`) and verify. Pilot history does not need to move.
- **In place:** snapshot, then apply the change to the existing volumes.

Verify with container health, the four `gc doctor` checks and a passing pilot run. No staging clone, restore drill, approval window or cutover approval is required. Update `FACTORY_SETUP.md` to name the current factory, and remove old projects you no longer need. Verify a snapshot before deleting, resetting, restoring over, or migrating any factory volume in place, including a disposable rehearsal factory volume. If an older cleanup command deletes a factory volume without that snapshot, do not run its deletion step.

## Existing backups

- `20261214T203329Z`: full data and home archives of `gascity-factory` on the guarded image `sha256:da1706de…`. This is the restore point for the retired original factory.
- Other directories under `~/.local/state/gascity/backups/` are older or metadata-only snapshots.
