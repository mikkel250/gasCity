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

Args and streams are UTF-8; comparison of exit status (0, 1 or 2) and output is
exact. Cases have finite stdin (closed on EOF), so they do not test behavior
with an open pipe. The existing public C6 gate continues to cover that case.

The runner imports and verifies Git objects and compiles the checked tree in a
networkless, resource-limited, unprivileged container. It rejects an unchanged
tree, non-descendants, symlinks, submodules and archive attributes. A fresh
container per case receives only the read-only executable and that case's
arguments and input over stdin. Expected outputs stay in the host process. The
runner disables Docker logging and discards actual case output and diagnostics;
no runner container has access to the suite, credentials or factory state.

The runner returns one JSON verdict on stdout. Save it outside the checkout if
needed. It identifies the candidate and verified tree, suite digest and image,
and includes a fixed reason and counts without case content. It exits 0 only
if at least one case ran and every case passed, 1 for a candidate failure, and
3 for invalid inputs or infrastructure failure. An oracle pass is not proof of
worker gate provenance or authorization to publish.

## Synthetic canaries

```sh
CATALOG_ORACLE_DOCKER=1 python3 -B -m unittest discover -s infra/tests -p test_catalog_oracle.py -v
```

This creates only temporary Git repos and runner containers; it does not use
live factory resources or hidden cases. The cleanup canary filters by the
runner's process label, so another local run does not affect its result.
