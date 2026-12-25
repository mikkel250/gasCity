# Host lineage verifier

`catalog.py` confirms on the host, before publishing, that each bead's tests came first, stayed unchanged and pass. It reads an [exported bundle](../oracle/README.md#export-from-an-existing-snapshot) and the operator's accepted plan. It takes no ledger, manifest, `red.json` or commit list, so nothing written inside the factory can steer it (audit F6). It publishes nothing and makes no network calls.

```sh
python3 -I infra/lineage/catalog.py --bundle-sha256 "$bundle_sha256" \
  --plan-sha256 "$plan_sha256" "$bundle" "$plan" "$candidate"
```

- `--bundle-sha256` is the digest in the exporter's receipt.
- `--plan-sha256` is the digest of the plan the operator accepted, recorded outside the factory. The plan file is refused before the bundle is opened if it differs.
- The base commit comes from the plan's `base_commit`.

It needs Python 3.11, Git and a local Docker daemon with the pinned Go image in `../oracle/catalog.py` already cached. A full run of the six-bead reference plan took 272 s on a ten-core host that other containers kept at a load average of 14 to 30; [timings](#measurements) depend heavily on that load.

## What it checks

1. **Plan.** Schema 2, ready, at least one bead, and every bead has test files and planned tests. The planner's [protected-path rules](../planner/scope.py) are applied to every listed path with no grants, so a protected path is refused even if the plan lists it. Beads are taken in the planner's order (`ordered_ancestors`), the order preflight writes and the judge assumes.
2. **Bundle.** The publisher's import: the bundle is unpacked only inside a networkless container, each object is rebuilt on the host and must hash to its ID, and strict `git fsck` must find nothing wrong or unreachable. Host Git never reads the bundle.
3. **History.** The commits from the base to the candidate form one chain with no merges.
4. **Commits.** For each bead in order there is exactly one test commit and then one implementation commit, with none missing or left over. The test commit adds exactly the bead's test files, as new regular files. The implementation commit changes only the bead's `Files` and deletes none. Every accepted test file has the same mode and blob in every later commit, including the candidate. Paths are whole byte strings from NUL-delimited `git ls-tree`, so a newline in a name can't imitate two declared names (audit F13).
5. **Judgements.** The [bead judge](../bead_judge/README.md) runs red and then green on each pair in the pinned image. This module holds no red or green rules of its own. A pass needs exit status 0 and a verdict for the same plan digest, bead, stage, parent and commit. Exit status 10 refuses the candidate. Anything else is an infrastructure failure.

Steps 1 to 4 finish for the whole chain before anything from the candidate runs. A run that judged fewer than two commits per bead never passes.

## Verdict

One JSON object on stdout. This is the "lineage verdict" contract in the [roadmap](../../docs/plans/frontier/roadmap-phase-1b.md#shared-contracts): the publisher should require `reason: pass` with its own `candidate`, `tree`, `bundle_sha256` and accepted `plan_sha256`.

| Exit | Meaning |
|---:|---|
| 0 | `reason` is `pass` |
| 1 | The candidate is refused |
| 3 | An input is wrong, or no verdict was possible. Never treat this as a refusal of the work or as a pass |

| Field | Content |
|---|---|
| `schema` | 1 |
| `reason` | A fixed word from the table below |
| `plan_sha256`, `bundle_sha256` | The digests given, once each file matched |
| `base`, `candidate`, `tree` | The plan's base, the candidate commit and its tree |
| `beads`, `judged` | Beads in the plan, and judgements that passed |
| `commits` | Only on a pass: every commit from base to candidate, oldest first |
| `bead`, `stage`, `commit`, `check`, `seed`, `path` | On a refusal, where it happened. `check` and `seed` come from the judge |
| `image` | The pinned Go image |
| `helper` | Only with `cleanup_failed`: the container to remove by hand |

Each `commits` entry uses the factory ledger's field names so the two can be compared, though the verifier never reads the ledger:

```json
{"bead": "C2", "stage": "green", "parent": "<red commit>", "commit": "<green commit>", "check": "green:pass", "seed": 123}
```

A red entry's `parent` is the commit the bead starts from. A green entry's `parent` is its red commit.

| Reason | Exit | Meaning |
|---|---:|---|
| `pass` | 0 | Every bead's pair is in order and passed both judgements |
| `history_not_linear` | 1 | A merge, or a commit that isn't on the chain from the base |
| `commit_count` | 1 | A bead has no pair of commits, or commits are left over |
| `bead_out_of_order` | 1 | A test commit adds another bead's test files |
| `test_commit_scope` | 1 | A test commit doesn't add exactly its bead's test files |
| `implementation_scope` | 1 | An implementation commit changes nothing, or something outside its `Files` |
| `accepted_test_changed` | 1 | An accepted test file differs in a later commit |
| `red_failed`, `green_failed` | 1 | The judge refused the commit; see `check` |
| `invalid_arguments`, `invalid_sha` | 3 | Bad command line |
| `invalid_plan`, `plan_mismatch`, `empty_plan`, `bead_without_tests`, `protected_path` | 3 | The plan is not one this gate accepts |
| `invalid_bundle`, `bundle_hash_mismatch`, `sha_mismatch` | 3 | The bundle is damaged, is not the exported one, or lacks the base or candidate |
| `judge_infrastructure` | 3 | The judge gave no clear verdict: timeout, out of memory or space, a Docker error, or its own infrastructure result |
| `nothing_judged` | 3 | The run ended without a judgement for every commit |
| `bundle_timeout`, `bundle_failed`, `cleanup_failed`, `interrupted`, `infra_error` | 3 | Docker, a signal or the host failed |

## The judge's container

The judge runs with the same isolation as the publisher's integration sandbox: no network, read-only root, no capabilities, `no-new-privileges`, user 65534, no image pull, no log driver, proxies cleared, a `noexec` `/tmp`, 1 CPU, 128 processes and no swap. Inputs arrive as a tar on stdin; nothing is mounted. A stop signal removes the container before the command exits.

**It differs from the publisher sandbox only in executable scratch (512 MB instead of 128 MB) and memory (1 GB instead of 512 MB).** This is a deviation from "reuse the existing sandbox" for the owner to judge at merge:

- The judge's green stage keeps its Go build cache in executable scratch and uses up to 163 MB. In the unchanged publisher sandbox every green judgement failed with `no space left on device`.
- A tmpfs is charged to the container's memory. Memory peaked at 444 MB on beads C1 to C6, which leaves too little of 512 MB for an eight-bead plan.

A test compares this module's whole `docker create` argument list with the publisher's, in order, and fails if anything else differs.

### Measurements

Taken on December 25, 2026 with the final bead judge (PR #69), in this container, on a ten-core host that other sessions' containers were loading. All twelve judgements of the reference chain passed.

| Host load average | Judgements | Wall time each |
|---|---|---|
| About 44 | C1 red to C3 green | 36 to 76 s |
| About 22 | C4 red to C6 green | 21 to 29 s |

Peaks over all twelve: 27 of 128 processes, 444 MB of 1 GB memory, 163 MB of 512 MB scratch, and no out-of-memory kill. The container's start, the tar and the bundle import added 0.4 to 4.8 s to the judge's own time. No measurement was taken on an idle host.

### Time limits

The judge allows itself 110 s for a judgement and reports running out as its own verdict (`infra:deadline`, exit 3). The container is stopped after 150 s, so that verdict can arrive: with the CPU limit lowered to 0.15 for one run, the verdict arrived after 111 s. Either limit ends the run with `judge_infrastructure`, never with a refusal of the candidate.

### Out of memory

A container in which the kernel killed any process for memory gives no verdict, whatever the judge printed. This matters for one case. The judge reports a killed test binary as infrastructure itself. A program that a test starts is different: when the kernel kills it, the test reports `signal: killed` and fails, and the judge blames the commit (exit 10). Docker sets `OOMKilled` for that container, and the verifier answers `judge_infrastructure`. A canary runs this case in a real container with a C5 program that takes memory until it is killed; without the `OOMKilled` check that canary reports `green_failed`. This was observed on Docker Desktop for macOS only.

## Gaps

- **`publisher.catalog.sandbox` has fixed sizes**, so this module repeats its create, start, inspect and remove sequence. Once the publisher's sandbox takes sizes, call it and delete the copy here.
- **The judge's own host flags exist only as prose** in its README, and they are larger (2 GB, 1 GB of scratch, 2 CPUs, 512 processes; about 13 s a judgement before the judge's last fixes, not measured since). Adopting them means changing two constants here and the CPU and process limits.
- **The publisher's import limits belong to its rehearsal target**: 119 objects of at most 8 KiB each. The six-bead reference chain has 42 objects. An eight-bead candidate with nested directories could exceed the count and would be refused as `invalid_bundle`.
- **A hostile candidate can attack its own judgement.** Test code from the commit runs as the judge's user inside the container and could forge that judgement's output. The commit checks in steps 2 to 4 run on the host and can't be reached this way. The charter accepts this until Phase 4.
- **Bead order is the planner's order.** Where `needs` leaves two beads unordered, the factory must run them in the order preflight writes, or the candidate is refused as `bead_out_of_order`.
- **Only Catalog plans work**, because the judge checks every plan against the approved Catalog spec.
- **No retries.** One unclear judgement ends the run with exit 3; run it again.
- **A slow host can be blamed on the candidate.** The judge runs on 1 CPU. If its test suite times out twice for lack of CPU, the judge reports a quality failure and the candidate is refused as `green_failed`. This was not seen, but the margin is thin on a busy host: at a load average of about 44, three of the twelve reference judgements took more than half of the judge's 110 s (63 to 72 s by its own clock).
- **Out-of-memory detection rests on Docker's `OOMKilled` flag.** It was set in every kill tried here (a child, a test binary and a program a test started), on one Docker version. If a runtime did not set it, a memory-killed program that a test runs would be refused as `green_failed`.
- The limits of the judge itself are listed in [its README](../bead_judge/README.md#what-it-cant-prove).

## Tests

```sh
python3 -m unittest infra.tests.test_catalog_lineage
CATALOG_LINEAGE_DOCKER=1 python3 -m unittest infra.tests.test_catalog_lineage.DockerCanaries
```

The first command uses real Git commits with the bundle import and the judge modelled. The second imports real bundles and runs the real judge in the pinned image; it took 427 s on the loaded host described above, and the first took 127 s. Both build the reference chain from the bead judge's tests.
