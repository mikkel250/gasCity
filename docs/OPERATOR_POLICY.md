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

## Rule 1 — Snapshot before any live maintenance write

1. **Freeze live:** Factory controller **stopped** (`docker compose stop` with grace). Persisted native suspension must still be `true` when the city is guarded. No open workflows, ambiguous dispatch, or guard latch you have not reconciled (see `PILOT_RUNBOOK.md`).
2. **Exclusivity:** No container may mount live `city-data` or `city-home` except the intentional one-shot jobs in an approved procedure. The helper script checks `docker ps --filter volume=…`.
3. **Record preimage** in `manifest.json` (helper writes this):
   - UTC timestamp and operator evidence path
   - Docker context, Compose project, service name
   - Controller container ID (if present), **stopped** state line (`StartedAt` / `FinishedAt`)
   - **Full image ID** the live service last used (not a tag)
   - Data and home **volume names** and short volume IDs
   - Optional: installation config digest if the runbook names one
4. **Archive (recommended):** `city-data` tarball at `city-data.tar.gz`. Include `city-home.tar.gz` when maintenance might affect login or supervisor registry; otherwise note in `manifest.json` that home was excluded (Cursor re-login may be required after a data-only restore).
5. **Stop** if manifest or archive steps fail. Do not begin maintenance writes on live.

Helper (from repo root):

```sh
bash infra/operator/volume-snapshot.sh --context desktop-linux --project gascity-factory
```

Options: `--archive-home`, `--skip-archive` (manifest only), `--backup-dir ~/.local/state/gascity/backups/<timestamp>`.

**Restore from snapshot (disaster recovery on live volume names):** Only in an approved recovery window. Stop live controller, verify no volume users, recreate volumes or remove and restore from tarball using the same `manifest.json` volume names, then recreate container per the **image ID recorded in the manifest**, not `latest`. Run the [restore drill](#rule-3--restore-drill) before trusting production. Cross-host restore has not been project-verified; treat as same-machine recovery until tested.

## Rule 2 — Clone first; live apply only after staging success

For any **new** maintenance procedure (first time this repo procedure touches **existing** live volumes):

1. Complete **Rule 1** on live (snapshot only; live still stopped).
2. **Clone `city-data`** (and `city-home` if the procedure mounts or depends on it) into staging volumes. Default staging project `gascity-factory-staging`:

```sh
bash infra/operator/volume-snapshot.sh --context desktop-linux --project gascity-factory \
  --clone-data-to gascity-factory-staging_city-data
# When home is required:
bash infra/operator/volume-snapshot.sh --context desktop-linux --project gascity-factory \
  --clone-home-to gascity-factory-staging_city-home
```

3. **Run the full maintenance procedure on staging** using the same image IDs and runbook commands, with Compose project `gascity-factory-staging` and the [staging compose override](../infra/operator/compose-staging.yaml). Success means: runbook acceptance checks pass, city stays suspended if the procedure requires it, and no drift versus the runbook’s postcheck.
4. **First live apply** of that procedure: only after step 3 succeeded once. Repeat **Rule 1** immediately before live writes (new timestamp directory). Live steps must match the staging recipe; do not improvise.

Repeat operations of an **already-proven** procedure still require **Rule 1** each time; clone rehearsal is required again only when the procedure, image pair, or managed file set changes materially.

`pilot-run launch` and dispatch release are **not** part of maintenance staging unless the owner explicitly expands the window.

## Rule 3 — Restore drill

**Cadence:** At least quarterly, and **mandatory** before the first live maintenance apply of a new procedure class.

**Where:** Staging clone only — never use the live project as the drill victim.

1. From a recent snapshot or clone, ensure staging volumes exist and live is not sharing them.
2. Start staging controller per `compose-staging.yaml` and pinned image ID from rollout evidence (same family as live guarded image).
3. Verify health and doctor:

```sh
docker --context desktop-linux compose --env-file /dev/null -p gascity-factory-staging \
  -f compose.yaml -f infra/operator/compose-staging.yaml up -d --wait --wait-timeout 180
docker --context desktop-linux compose --env-file /dev/null -p gascity-factory-staging \
  exec -T -w /factory/city city gc doctor --check config-valid,config-refs,config-semantics,controller
```

4. **Spot-check history:** `pilot-run status RUN_ID` for at least one **closed pass** run directory still present under `/factory/pilot-runs/` (pick ID from manifest census or prior evidence). Do not launch new model work unless dispatch is separately approved.
5. Record results in `~/.local/state/gascity/backups/<timestamp>/restore-drill.json` (`ok`, staging project, image ID, doctor exit, run ID checked).
6. Stop staging controller when finished. Live volumes were not modified if staging project and volume names were correct.

If the drill fails, fix snapshot/clone procedure or restore mechanics before any live maintenance.

## Agent autonomy (standing tiers)

These tiers sit under `AGENTS.md` human-control rules. They do **not** authorize paid overages, dispatch release, or `docker compose down --volumes` on live.

| Tier | Scope | Owner approval |
|------|--------|----------------|
| **A** | Repo edits, `infra/tests/*` disposable rehearsals, read-only stopped preflight, Rule 1 snapshot while live already stopped | None |
| **B** | Full maintenance procedure on **staging clone** after offline rehearsal + stopped preflight; restore drills on staging; write `restore-drill.json` | None; report evidence paths |
| **C** | First live apply of a new procedure class; any live maintenance without a current snapshot; restore onto **live** volume names; dispatch release; provider/model/profile changes on live city | Explicit per window |

**Reporting:** For Tier A/B, omit repetitive “not installed” disclaimers on read-only preflight. State pass/fail, evidence directory, and blockers. For Tier C, state what approval is missing.

## Related documents

- `PILOT_RUNBOOK.md` — workload commands, suspended migration, stopped preflight
- `docs/evidence/2026-12-08-worker-guard-package/exact-rollout.md` — paired image recreation (narrow config backup)
- `infra/operator/live-stopped-preflight-run.sh` — Step 1 observe-only live checks
- `FACTORY_SETUP.md` — volume layout and preserve-state warnings