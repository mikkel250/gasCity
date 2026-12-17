# Factory backup and restore policy

**Owner policy, December 17, 2026.** The factory is greenfield and its data is disposable. Agents may stop, rebuild, recreate, replace, migrate or reset any `gascity-factory*` Compose project and its volumes without asking. The one requirement is a restorable snapshot before any destructive change. Owner hard stops are listed in [`AGENTS.md`](../AGENTS.md#hard-stops-ask-the-owner-first).

This replaces the earlier Rules 1–3 (snapshot, staging clone, restore drill), Tier C approval windows, and replacement-first cutover gates. That text is in Git history at commit `053a344` if you need its technical detail. It is not a procedure to follow.

Backups live under `~/.local/state/gascity/backups/` (`umask 077`). Never commit archives, `city-home` contents or credentials to Git. Don't delete backups without owner approval.

## Snapshot before destructive changes

"Destructive" means deleting, resetting or restoring over a factory volume, or an in-place migration that rewrites its data. Starting, stopping, rebuilding images and recreating containers on the same volumes are not destructive and need no snapshot.

1. Stop the controller: `docker --context desktop-linux compose -p PROJECT stop`.
2. Run the helper from the repo root. Any local factory image works as the tar image; it ships GNU tar.

```sh
ARCHIVE_IMAGE_ID=$(docker --context desktop-linux image inspect --format '{{.Id}}' gascity-factory-option-c:composer-pilot-v1)
bash infra/operator/volume-snapshot.sh --context desktop-linux --project PROJECT \
  --archive-image "$ARCHIVE_IMAGE_ID" --archive-home
```

3. Check that the new directory has `manifest.json` plus `city-data.tar.gz` and `city-home.tar.gz`, and that their SHA-256 hashes match `archive_sha256` in the manifest. That's the backup. Carry on.

**Common snags:**

- GNU tar can't archive Unix sockets. If the helper reports a stale Cursor `worker.sock` in `city-home`, rerun with `--omit-home-worker-socket .cursor/projects/PROJECT/worker.sock`, once per socket.
- The helper refuses exited helper containers it can't account for. Pass `--allow-exited-helper FULL_ID` for leftover one-shot jobs, or remove containers you created that you no longer need.
- If the helper refuses for some other reason that doesn't affect backup integrity, take a plain archive of each stopped volume instead and record its hash:

```sh
docker --context desktop-linux run --rm --network none --user 0:0 \
  -v VOLUME:/src:ro "$ARCHIVE_IMAGE_ID" \
  tar --create --gzip --file=- --numeric-owner --acls --xattrs '--xattrs-include=user.*' -C /src . \
  > "$BACKUP_DIR/VOLUME.tar.gz"
shasum -a 256 "$BACKUP_DIR/VOLUME.tar.gz" > "$BACKUP_DIR/VOLUME.tar.gz.sha256"
```

## Restore

1. Stop any controller using the target volumes.
2. Verify the archive hash against the manifest.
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

- **Fresh volumes:** build from the current source, start on new volumes, carry the Cursor login over (see `AGENTS.md`), and verify. This is usually the easiest route because pilot history doesn't need to move.
- **In place:** snapshot, then apply the change to the existing volumes.

Verify with container health, the four `gc doctor` checks and a passing pilot run. No staging clone, restore drill, approval window or cutover approval is required. Update `FACTORY_SETUP.md` to name the current factory, and remove old projects and volumes you no longer need, after a snapshot if they hold anything worth keeping.

## Existing backups

- `20261214T203329Z`: full data and home archives of `gascity-factory` on the guarded image `sha256:da1706de…`. This is the restore point for the retired original factory.
- Other directories under `~/.local/state/gascity/backups/` are older or metadata-only snapshots.
