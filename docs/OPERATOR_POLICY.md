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
ARCHIVE_IMAGE_ID=$(docker --context desktop-linux image inspect --format '{{.Id}}' "${LOCAL_FACTORY_IMAGE:?Set the local tar image}") &&
bash infra/operator/volume-snapshot.sh --context desktop-linux --project PROJECT \
  --archive-image "$ARCHIVE_IMAGE_ID" --archive-home
```

3. Check that the new directory has `manifest.json` plus `city-data.tar.gz` and `city-home.tar.gz`, and that their SHA-256 hashes match `archive_sha256` in the manifest. That's the backup. Carry on.

**Common snags:**

- GNU tar can't archive Unix sockets. If the helper reports a stale Cursor `worker.sock` in `city-home`, rerun with `--omit-home-worker-socket .cursor/projects/PROJECT/worker.sock`, once per socket.
- The helper refuses exited helper containers it can't account for. Pass `--allow-exited-helper FULL_ID` for leftover one-shot jobs, or remove containers you created that you no longer need.
- If the helper still refuses or Docker or tar fails, resolve its reported blocker and retry. Don't bypass its active-mount or tar warning checks. Do not change or delete the project's volumes without complete archives and a valid helper manifest containing matching hashes and the controller image ID.

### Back up retained rehearsal volumes

The Option C, pilot-profile and exact worker-guard rehearsals can leave anonymous volumes after removing their controllers. Back up each retained volume separately by its exact ID. Use the `data` and `home` IDs printed by the rehearsal, not the live volume names. Set `CONTEXT` to the Docker context used for that rehearsal, `ROLE` to `data` or `home`, `VOLUME` to the corresponding ID, and `ARCHIVE_IMAGE_ID` to the inspected local tar image ID from that context. Use this procedure only for anonymous volumes without a controller. Run it on a quiescent Docker context: stop all containers and keep them stopped until backup and cleanup are finished. This rules out active bind mounts into the volume tree as well as named volume mounts. If you cannot quiesce the context, keep the volumes.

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
  users=$(docker --context "$CONTEXT" ps --quiet) || exit 1
  if [ -n "$users" ]; then
    printf 'Docker context still has active containers: %s\n' "$CONTEXT" >&2
    exit 1
  fi
  backup_root="$HOME/.local/state/gascity/backups"
  mkdir -p "$backup_root"
  backup_dir=$(mktemp -d "$backup_root/$(date -u +%Y%m%dT%H%M%SZ)-rehearsal.XXXXXXXX")
  cd "$backup_dir"
  archive="city-$ROLE.tar.gz"
  if ! docker --context "$CONTEXT" run --rm --pull never --network none --user 0:0 \
      --mount "type=volume,source=$VOLUME,target=/src,readonly,volume-nocopy" \
      "$ARCHIVE_IMAGE_ID" tar --create --gzip --file=- --numeric-owner --acls --xattrs \
      '--xattrs-include=user.*' -C /src . > "$archive.partial" 2> archive.stderr ||
      [ -s archive.stderr ]; then
    printf 'Archive failed or emitted warnings; see %s/archive.stderr\n' "$PWD" >&2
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

## Restore

From the repo root, set `BACKUP_DIR` to the verified snapshot, `RESTORE_PROJECT` to an unused Compose project name, and `ARCHIVE_IMAGE_ID` to a local GNU tar image as above. Keep the original volumes intact. Verify every recorded archive hash before creating any volumes, then extract the archived roles. A data-only snapshot restores `city-data` only; it does not restore the Cursor login. Run the block below as a unit: the controller starts only after archives have been verified and extracted. If the restore fails, use a different unused project name for any retry.

```sh
(
  set -eu
  : "${BACKUP_DIR:?}" "${RESTORE_PROJECT:?}" "${ARCHIVE_IMAGE_ID:?}"
  repo_root=$(pwd -P)
  cd "$BACKUP_DIR"
  checksums=$(jq -er '.archive_sha256 | objects |
    select(keys == ["data"] or keys == ["data", "home"]) |
    select(all(.[]; type == "string" and test("^[0-9a-f]{64}$"))) |
    to_entries[] | "\(.value)  city-\(.key).tar.gz"' manifest.json)
  printf '%s\n' "$checksums" | shasum -a 256 -c -
  roles=$(printf '%s\n' "$checksums" | awk '{sub(/\.tar\.gz$/, "", $2); print $2}')
  image=$(jq -er '.controller_image | select(type == "string" and test("^sha256:[0-9a-f]{64}$"))' manifest.json)
  docker --context desktop-linux image inspect "$image" >/dev/null
  export GASCITY_FACTORY_IMAGE="$image"
  compose() { docker --context desktop-linux compose -p "$RESTORE_PROJECT" -f "$repo_root/compose.yaml" -f "$repo_root/infra/compose-qualified.yaml" "$@"; }
  existing=$(compose ps --all --quiet)
  volumes=$(docker --context desktop-linux volume ls --format '{{.Name}}')
  test -z "$existing"
  for role in city-data city-home; do
    if printf '%s\n' "$volumes" | grep -Fxq -- "${RESTORE_PROJECT}_${role}"; then exit 1; fi
  done
  for role in $roles; do
    volume="${RESTORE_PROJECT}_${role}"
    docker --context desktop-linux volume create \
      --label "com.docker.compose.project=$RESTORE_PROJECT" \
      --label "com.docker.compose.volume=$role" "$volume"
    docker --context desktop-linux run --rm -i --pull never --network none --user 0:0 \
      --mount "type=volume,source=$volume,target=/tree,volume-nocopy" \
      "$ARCHIVE_IMAGE_ID" tar --extract --gzip --file=- --directory=/tree --numeric-owner --same-owner \
      --same-permissions --acls --xattrs '--xattrs-include=user.*' < "${role}.tar.gz"
  done
  compose up --no-build --pull never -d --wait city
  compose exec -T -w /factory/city city gc doctor --check config-valid,config-refs,config-semantics,controller
)
```

A same-host archive restore was verified on December 15 (`docs/handoffs/2026-12-15-rule3-archive-recovery-passed.md`). Cross-host restore hasn't been tested; if the factory moves hosts, test it then.

## Upgrades

Pick the simplest route that works:

- **Fresh volumes:** follow the [qualified Option C and profile route](../PILOT_RUNBOOK.md#option-c-and-composer-profile-fresh-volumes), including its pre-dispatch image, gate, and guard checks. Carry the Cursor login over (see `AGENTS.md`); pilot history does not need to move.
- **In place:** snapshot, then apply the change to the existing volumes.

Verify with container health, the four `gc doctor` checks and a passing pilot run. No staging clone, restore drill, approval window or cutover approval is required. Update `FACTORY_SETUP.md` to name the current factory only after the replacement qualifies. Remove old projects you no longer need. Verify a snapshot before deleting, resetting, restoring over, or migrating any factory volume in place, including a disposable rehearsal factory volume. If an older cleanup command deletes a factory volume without that snapshot, do not run its deletion step.

## Existing backups

- `20261214T203329Z`: full data and home archives of `gascity-factory` on the guarded image `sha256:da1706de…`. This is the restore point for the retired original factory.
- Other directories under `~/.local/state/gascity/backups/` are older or metadata-only snapshots.
