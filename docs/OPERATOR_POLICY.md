# Factory backup and restore policy

**Owner policy, December 17, 2026.** The factory is greenfield and its data is disposable. Agents may stop, rebuild, recreate, replace, migrate or reset any `gascity-factory*` Compose project and its volumes without asking. The one requirement is a restorable snapshot before any destructive change. Owner hard stops are listed in [`AGENTS.md`](../AGENTS.md#hard-stops-ask-the-owner-first).

This replaces the earlier Rules 1–3 (snapshot, staging clone, restore drill), Tier C approval windows, and replacement-first cutover gates. That text is in Git history at commit `053a344` if you need its technical detail. It is not a procedure to follow.

Backups live under `~/.local/state/gascity/backups/` (`umask 077`). Never commit archives, `city-home` contents or credentials to Git. Don't delete backups without owner approval.

## Snapshot before destructive changes

"Destructive" means deleting, resetting or restoring over a factory volume, or an in-place migration that rewrites its data. Starting, stopping, rebuilding images and recreating containers on the same volumes are not destructive and need no snapshot.

1. Stop the controller: `docker --context desktop-linux compose -p PROJECT stop`.
2. Run the helper from the repo root. Any local factory image works as the tar image; it ships GNU tar.

```sh
ARCHIVE_IMAGE_ID=$(docker compose config --images)
ARCHIVE_IMAGE_ID=$(docker --context desktop-linux image inspect --format '{{.Id}}' "$ARCHIVE_IMAGE_ID")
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
    test -z "$(docker --context desktop-linux ps --quiet --filter "volume=$volume")"
    if ! docker --context desktop-linux run --rm --network none --user 0:0 \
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

## Restore

1. Stop any controller using the target volumes.
2. From the backup directory, verify both archive hashes against the manifest before restoring:

   ```sh
   jq -er '.archive_sha256 | [.data, .home] | select(all(.[]; type == "string" and test("^[0-9a-f]{64}$"))) | "\(.[0])  city-data.tar.gz\n\(.[1])  city-home.tar.gz"' manifest.json > restore-checksums.txt &&
     shasum -a 256 -c restore-checksums.txt
   ```

   Stop if either command fails. This works for both the snapshot helper and the manual fallback.
3. Restore into an empty volume. Use a new volume name when you can, so the damaged copy survives until the restore checks out.

```sh
docker --context desktop-linux volume create NEW_VOLUME
docker --context desktop-linux run --rm -i --network none --user 0:0 \
  -v NEW_VOLUME:/tree "$ARCHIVE_IMAGE_ID" \
  tar --extract --gzip --file=- --directory=/tree --numeric-owner --same-owner \
  --same-permissions --acls --xattrs '--xattrs-include=user.*' < BACKUP_DIR/city-data.tar.gz
```

4. Start a controller on the restored volumes. Use the image recorded as `controller_image` in the manifest, unless you're deliberately moving to a newer image. Check container health and `gc doctor --check config-valid,config-refs,config-semantics,controller`.

A same-host archive restore was verified on December 15 (`docs/handoffs/2026-12-15-rule3-archive-recovery-passed.md`). Cross-host restore hasn't been tested; if the factory moves hosts, test it then.

## Upgrades

Pick the simplest route that works:

- **Fresh volumes:** [load the qualified image](../FACTORY_SETUP.md#load-the-image-on-a-new-host) if needed, then start on new volumes with `docker compose -p NEW_PROJECT up -d --wait`. For a new image revision, first qualify it in rehearsal and select its exact local ID with `GASCITY_FACTORY_IMAGE`. Carry the Cursor login over (see `AGENTS.md`) and verify. Pilot history does not need to move.
- **In place:** snapshot, then apply the change to the existing volumes.

Verify with container health, the four `gc doctor` checks and a passing pilot run. No staging clone, restore drill, approval window or cutover approval is required. Update `FACTORY_SETUP.md` to name the current factory, and remove old projects you no longer need. Verify a snapshot before deleting, resetting, restoring over, or migrating any factory volume in place, including a disposable rehearsal factory volume. If an older cleanup command deletes a factory volume without that snapshot, do not run its deletion step.

## Existing backups

- `20261214T203329Z`: full data and home archives of `gascity-factory` on the guarded image `sha256:da1706de…`. This is the restore point for the retired original factory.
- Other directories under `~/.local/state/gascity/backups/` are older or metadata-only snapshots.
