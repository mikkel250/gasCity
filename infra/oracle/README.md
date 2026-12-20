# External Catalog oracle

This is a host-side evaluator, not a factory gate installation. It takes a Git
bundle containing the candidate and its trusted base. It does not access any
factory volume, choose a candidate, run a model, or publish. The operator must
obtain the bundle separately and use the base SHA from the approved plan, not
from the bundle or a worker report. Live snapshot/export and publisher wiring
are not part of this slice.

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

## Synthetic canaries

```sh
CATALOG_ORACLE_DOCKER=1 python3 -B -m unittest discover -s infra/tests -p test_catalog_oracle.py -v
```

This creates only temporary Git repos and runner containers; it does not use
live factory resources or hidden cases. The cleanup canary filters by the
runner's process label, so another local run does not affect its result.
