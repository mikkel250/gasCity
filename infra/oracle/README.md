# External Catalog oracle

This is a host-side evaluator, not a factory gate installation. It takes a Git
bundle containing the candidate and its trusted base. It does not access any
factory volume, choose a candidate, run a model, or publish. The operator must
use the base SHA from the approved plan, not from the bundle or a worker
report. The separate exporter below can obtain the bundle. Neither tool
installs a gate or publishes.

```sh
python3 -I infra/oracle/catalog.py --suite-sha256 "$approved_suite_sha256" \
  "$bundle" "$suite" "$trusted_base_sha" "$candidate_sha"
```

Take `--suite-sha256` from the approved plan record, not by hashing the file you
are about to run. It is 64 lowercase hex digits. A suite with any other digest is
refused with `suite_mismatch` before its cases are parsed or the bundle is opened.

After the candidate passes, the runner builds the base commit and runs the same
suite on it. A suite the base also passes cannot tell the two apart, so the
verdict is `suite_not_discriminating`. For an approved behavior-preserving change
(a refactor), add `--expect-base-pass` to allow that. The flag drops the
requirement that the base fail: a base pass, wrong answer or timeout is then
accepted. The base must still build and
start in at least one case, and the flag never excuses a failing candidate. Every verdict
after argument parsing records it as `expect_base_pass`.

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

The runner imports and verifies Git objects and compiles each checked tree in a
networkless, resource-limited, unprivileged container. It rejects an unchanged
tree, non-descendants, symlinks, submodules and any `.gitattributes` file. A fresh
container per case receives only the read-only executable and that case's
arguments and input over stdin. The compiled program and each case's input and output carry a SHA-256, so a stream
that Docker cut short or added to is `infra_error`, not an answer. Expected outputs stay in the host process. The
runner disables Docker logging, clears Docker client proxy variables, and
discards actual case output and diagnostics. No runner container is given the
suite file, credentials or factory state. Each case gets a three-second program
budget; a separate runner deadline covers Docker startup and attachment.

Except for `--help`, the runner returns one JSON verdict on stdout. Save it
outside the checkout if needed. It includes the image, fixed reason and counts
without case content, plus the base, candidate, tree and suite digest as those
values become available. `passed` appears only once every candidate case has
run; an infrastructure failure leaves it out. Every case runs even after a failure, so a count never
gives away which case failed. Evaluation exits 0 only if at least one case ran,
all passed and the base check succeeded, 1 for a candidate failure, and 3 for
invalid inputs, a failed base check or infrastructure failure.

The base is checked only after the candidate passes. `base_passed` is the number
of cases it passed, and `base_built` is `false` if it has no Go source in its
root directory (tests aside). Such a base passes no case, so any suite satisfies the check; it
says nothing about how strong the suite is.

| Reason | Exit | Meaning |
|---|---|---|
| `suite_mismatch` | 3 | The suite is not the approved one |
| `suite_not_discriminating` | 3 | The base passes every case and `--expect-base-pass` was not given |
| `base_build_failed` | 3 | The base has Go source that did not build into a program |
| `base_inconclusive` | 3 | The base failed cases, but none by finishing with a wrong answer. With `--expect-base-pass`: it started in no case. The base counts are omitted |
| `case_killed` | 1 | A signal ended the candidate's program, or it exited with a status above 128 |
| `case_not_started` | 1 | The candidate's program could not be started, or exited 125, 126 or 127 |

If cases fail in different ways, the verdict gives the first applicable reason in
this order: `case_mismatch`, `case_output_limit`, `case_timeout`,
`case_out_of_memory`, `case_killed`, `case_not_started`.

Only a wrong answer counts as the base failing the suite. Timeouts, kills, failed
starts and output overruns can depend on the host, so they don't count; neither
does a Docker failure. If the base really does
hang, the suite also needs a case the base finishes with a wrong answer.

A pass records behavior for the supplied cases in this environment;
it does not establish behavior outside the sandbox, prove worker gate provenance,
or authorize publishing.

## Export from an existing snapshot

After the run is terminal and you have confirmed its deterministic gate result,
use the exact checked candidate SHA and the base SHA from the approved plan.
Use a verified `city-data.tar.gz` snapshot of that project taken after the
run, and take `data_sha256` from `manifest.json` at `archive_sha256.data`.
Follow the [operator snapshot policy](../../docs/OPERATOR_POLICY.md); a data-only
snapshot is sufficient for export. Keep the archive private. Choose a new
bundle filename in a private (`0700`) output directory outside this checkout.
Use a directory whose ancestors other users cannot replace, such as one
created by `mktemp -d` in the system temporary directory:

```sh
python3 -I infra/oracle/export_candidate.py \
  --context desktop-linux --snapshot-sha256 "$data_sha256" \
  "$backup_dir/city-data.tar.gz" "$bundle" "$trusted_base_sha" "$candidate_sha"
```

The exporter never attaches to a factory container or volume. It checks the
archive digest against the supplied value and copies only regular Git object
files to a networkless, mount-free helper using the evaluator's pinned image.
It refuses linked object store paths and Git alternates. Compressed input,
expanded input, selected objects and bundle output are capped at 256 MiB,
1 GiB, 24 MiB and 16 MiB respectively. Hash verification uses a private
scratch file in the output directory, so allow room for the archive copy.
The helper imports the completed bundle into an empty Git repository and
checks its reachable objects before returning it. The bundle includes the
candidate's full reachable history; keep it private. The snapshot digest identifies the input bytes; it
is not proof of their origin or of the run's gate result.

Exit `0` emits a JSON receipt with `reason: exported`, the snapshot digest,
expected commit SHAs, bundle size and SHA-256. Exit `3` is a refusal or
infrastructure failure. A receipt with `staging_cleanup_failed: true` is still a successful
export; inspect the private output directory for a leftover `.gascity-export-*`
staging directory. If the process is killed without a receipt, inspect the
output before retrying with a fresh filename. A `cleanup_failed` receipt names
the exact `helper` and Docker `context` to check after Docker recovers. Without
such a receipt, list export helpers on the same context
(`docker --context "$context" ps -a --filter label=org.gascity.export.pid`). Inspect the candidate
helper's creation time and PID label. Remove it by container ID only after
confirming that it belongs to the failed invocation and is no longer in use.
The receipt is an export record,
not evidence of gate provenance, oracle acceptance, or authorization to
publish. Run the evaluator separately against the bundle and the same two SHAs.
Set `DOCKER_CONTEXT` to the export context if it differs from your default.

## Synthetic canaries

```sh
CATALOG_ORACLE_DOCKER=1 python3 -B -m unittest discover -s infra/tests -p test_catalog_oracle.py -v
CATALOG_ORACLE_DOCKER=1 python3 -B -m unittest discover -s infra/tests -p test_catalog_export.py -v
```

These use temporary Git repos, runner containers and synthetic archives;
they do not use factory volumes or hidden cases. They cover the control, a no-op
candidate, the wrong suite and a refactor with `--expect-base-pass`. The oracle cleanup canary
filters by the runner's process label, so another local run does not affect its
result.
