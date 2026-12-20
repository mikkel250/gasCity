# External Catalog oracle

This is a host-side evaluator, not a factory gate installation. It takes a Git
bundle containing the candidate and its trusted base. It does not access any
factory volume, choose a candidate, run a model, or publish. The operator must
use the base SHA from the approved plan, not from the bundle or a worker
report. The separate exporter below can obtain the bundle. Neither tool
installs a gate or publishes.

```sh
python3 -I infra/oracle/catalog.py "$bundle" "$suite" "$trusted_base_sha" "$candidate_sha"
```

Use a local Docker daemon with the digest pinned in `catalog.py` available
locally. Both inputs must be regular files. Keep the suite outside the checkout,
owned by the operator and mode `0600`. Never put a held-out suite in a model
prompt, the factory container, a Docker build context, or Git. Use synthetic data
for setup and troubleshooting. The suite is a non-empty JSON array (at most 24
cases) of objects with exactly these keys:

```json
[{"args":["AA-123"],"stdin":"","exit":0,"stdout":"AA-123\n","stderr":""}]
```

The suite is at most 128 KiB. Each case accepts at most 16 UTF-8 arguments
(up to 1 KiB each, without NUL) and 64 KiB per UTF-8 stream. Comparison of exit
status (0, 1 or 2) and output is exact. Cases have finite stdin (closed on EOF),
so they do not test behavior with an open pipe. The existing public C6 gate
continues to cover that case.

The runner imports and verifies Git objects and compiles the checked tree in a
networkless, resource-limited, unprivileged container. It rejects an unchanged
tree, non-descendants, symlinks, submodules and any `.gitattributes` file. A fresh
container per case receives only the read-only executable and that case's
arguments and input over stdin. Expected outputs stay in the host process. The
runner disables Docker logging, clears Docker client proxy variables, and
discards actual case output and diagnostics. No runner container is given the
suite file, credentials or factory state. Each case gets a three-second program
budget; a separate runner deadline covers Docker startup and attachment.

Except for `--help`, the runner returns one JSON verdict on stdout. Save it
outside the checkout if needed. It includes the image, fixed reason and counts
without case content, plus the base, candidate, tree and suite digest as those
values become available. Evaluation exits 0 only if at least one case ran and
all passed, 1 for a candidate failure, and 3 for invalid inputs or infrastructure
failure. A pass records behavior for the supplied cases in this environment;
it does not establish behavior outside the sandbox, prove worker gate provenance,
or authorize publishing.

## Export from the factory

After the run is terminal and you have confirmed its deterministic gate result,
use the exact checked candidate SHA, not a mutable branch or worktree. Use the
base SHA from the approved plan. Create a private (`0700`) output directory
outside this checkout and choose a new bundle filename:

```sh
python3 -I infra/oracle/export_candidate.py \
  --context desktop-linux --project gascity-factory-clean-v1 \
  "$bundle" "$trusted_base_sha" "$candidate_sha"
```

This uses Docker's `volume-subpath` support and the same locally available pinned
image as the evaluator. It mounts only `pilot/.git/objects` from the project's
local `city-data` volume, read-only, as the factory UID in a networkless
container. It ignores source Git configuration, branches and worktrees, and
rejects an object store with an `alternates` file. The full reachable history
of the selected candidate is included; treat the bundle as private. It does
not mount Cursor login data, stop the controller, or read oracle cases. A
concurrent object repack can cause an export refusal; it cannot change the
exact content the oracle verifies. Keep the existing controller container
(running or stopped) attached to its source volume until export finishes. Do
not export during controller or volume removal, replacement, or restore.
Docker can recreate a missing volume at helper creation. The exporter rechecks
source identity before starting the helper and before writing the bundle. It
does not remove replacement volumes. After a failure during a storage change,
confirm the volume identity and state before retrying.

Exit `0` emits a JSON receipt with `reason: exported`, the source volume,
expected commit SHAs, bundle size and SHA-256. Exit `3` is a refusal or
infrastructure failure. A receipt with `staging_cleanup_failed: true` is still a successful
export; inspect the private output directory for a leftover `.gascity-export-*`
staging directory. If the process is killed without a receipt, inspect the
output before retrying with a fresh filename. A `cleanup_failed` receipt names
the exact `helper` and Docker `context` to check after Docker recovers. Without
such a receipt, list export helpers on the same context
(`docker ps -a --filter label=org.gascity.export.pid`). Inspect the candidate
helper's creation time, PID label, and exact source
volume mount. Remove it by container ID only after confirming that it belongs
to the failed invocation and is no longer in use. An abandoned helper can
block volume maintenance. The receipt is an export record,
not evidence of gate provenance, oracle acceptance, or authorization to
publish. Run the evaluator separately against the bundle and the same two SHAs.

## Synthetic canaries

```sh
CATALOG_ORACLE_DOCKER=1 python3 -B -m unittest discover -s infra/tests -p test_catalog_oracle.py -v
CATALOG_ORACLE_DOCKER=1 python3 -B -m unittest discover -s infra/tests -p test_catalog_export.py -v
```

These create only temporary Git repos, runner containers and synthetic volumes;
they do not use live factory state or hidden cases. The oracle cleanup canary
filters by the runner's process label, so another local run does not affect its
result. The exporter canaries leave their synthetic volumes in place. To find
completed fixtures for manual cleanup, list volumes on the test's Docker
context with the label `org.gascity.fixture=catalog-export` and remove only the
exact fixture volumes from runs that have finished.
