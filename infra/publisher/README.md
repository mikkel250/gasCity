# Synthetic Catalog publisher rehearsal

This host-only command checks a synthetic bundle. **It does not run a live
integration queue, select work, access a factory volume, or establish factory
gate provenance.** Its only publish target is the disposable
`mikkel250/gascity-bootstrap-rehearsal-20261220212555-477a79` (ID `1504844954`)
through the same-named `mikkel250-alt` fork (ID `1504879255`). Both `main` refs
must still point to the README seed below. No remote, branch, identity or
credential override is accepted.

## Check without GitHub

Use a trusted host with Git, Python 3, and a local Docker daemon with the pinned
Gitleaks and Go images in `catalog.py` already cached. Supply a full-history
synthetic [export](../oracle/README.md#export-from-an-existing-snapshot) of at
most 16 MiB and its expected SHA-256. Use the **independently approved** ordered
commit SHAs, oldest first, ending at the exact checked candidate. Do not derive
that list from a worker report, bundle, or export receipt. The receipt identifies
bytes; it neither authorizes publication nor substitutes for oracle acceptance.
Use only public synthetic cases in a private `0600` suite file outside the
checkout, following the [oracle format](../oracle/README.md). Never use a
held-out suite or live candidate here.

```sh
base=4fd72401957fad4bdd7677ab994d378e644ce267
python3 -I infra/publisher/catalog.py --bundle-sha256 "$bundle_sha256" \
  --suite-sha256 "$approved_suite_sha256" \
  --approved "$first" --approved "$candidate" \
  "$bundle" "$suite" "$base" "$candidate"
```

`--suite-sha256` is required and comes from the approved plan record. The publisher
passes it to the oracle and refuses a verdict for any other suite. Add
`--expect-base-pass` only for an approved behavior-preserving change; a verdict
whose recorded flag differs from yours is refused. Every oracle refusal is
reported here as `oracle_failed`; run the [oracle](../oracle/README.md) directly for its reason.

Repeat `--approved` exactly once per outgoing commit (one to sixteen). The
command stages the bundle privately, checks its digest, imports into a clean
bare Git repository, checks object integrity, then compares every commit and
parent to the approved chain. It never rebases or creates commits.

- Each tree must preserve `README.md` and may add only `go.mod`, `main.go` and
  `main_test.go`. All four are required at the tip. `synthetic-canary.txt` is
  allowed **only** in earlier trees for the deletion canary. Only regular
  `100644` files are accepted. Raw commits and files must each be nonempty,
  at most 8 KiB, and printable ASCII plus tab, CR or LF.
- A pinned Gitleaks container scans each raw commit (including metadata and
  messages), path and blob in every outgoing tree as separate stdin inputs.
  Candidate configuration and inline exceptions cannot suppress the scanner.
  A pass requires empty JSON findings, exact byte counts and successful exits.
- A publisher-owned Go parser reads only `main_test.go` in a separate sandbox
  without running candidate code. It must find 1–256 distinct top-level test
  functions named `Test` or `Test` followed by a non-lowercase character.
  `TestMain` is refused. A fresh pinned Go container checks `gofmt` and runs
  uncached `go test` on the exact tip. It must exit zero, report a run then a
  pass for every listed test, report no failures or skips and end in a package
  pass. These containers have no network, credentials or host mounts.
- Candidate code can influence test output. Missing or negative evidence can
  block publication, but a passing report cannot prove test quality or that
  tests actually ran. The factory's red/green gates enforce test-first workflow
  and test immutability upstream. The independent oracle decides behavior on
  the staged bundle. Only a nonempty pass matching the base, candidate, tree,
  suite digest and `--expect-base-pass` choice qualifies. This fixture's base has
  no Go program, so the oracle's base check passes with any suite here. `state: checked` stops here.

## Explicit disposable publication

Only for an authorized rehearsal, add `--publish` to the same command. It
repeats the checks before requesting the `mikkel250-alt` login from `gh`.
It verifies the account (ID `371598472`), repository IDs, fork parent,
permissions and base refs. The same credential authenticates GitHub API and
HTTPS Git; it never switches the active `gh` account. It pushes the literal
candidate SHA to one generated fork branch with a create-only lease, verifies
that ref, and opens one PR against upstream `main` with maintainer edits off.
It checks both main refs and reads back the open, unmerged PR and exact head.
There is no merge, update, delete or retry operation.

GitHub opens the PR by branch name, not by commit SHA. A separate fork writer
could move the branch before GitHub opens the PR or after the publisher checks
it. This does not change upstream `main` or merge the PR. The disposable
rehearsal accepts this risk; readback rejects a mismatch it sees but does not
lock the branch or prevent the PR from opening.

If the factory starts provisioning forks for live publication, fork setup must
apply an active branch ruleset to the generated publication branches. Allow
creation, restrict updates and deletions, and allow neither bypasses nor fork
sync updates. The live publisher must verify that protection before pushing
and again before opening a PR, and refuse publication if it cannot confirm it.
Fork provisioning owns the ruleset; the publisher must not change it.

Except for help, stdout is a JSON receipt. Exit `0` means `checked` or
`open_pr`; exit `3` means refusal or failure. **Do not retry blindly.**
`not_published` precedes any push. On timeout or interruption the publisher
kills the outstanding Git push process group, including its HTTPS helpers.
`push_unconfirmed` means the branch may still exist on GitHub even after local
cleanup. `branch_created` means the push succeeded but PR creation was not
attempted. `pr_unconfirmed` means the PR may already exist. Reconcile the
reported fork, branch, candidate and PR number (if present) on GitHub before
any retry. GitHub takes a base branch name, not a base SHA, when opening a PR.
If `main` moved during creation, the publisher refuses to certify the PR but
cannot prevent it from opening. The rehearsal owner must close any such PR
without merging and account for the fork branch before authorizing a retry.
If killed without a receipt, inspect recent `synthetic-*` branches and PRs
first. If a receipt reports `cleanup_failed`, check the named `helper` after
the Docker daemon responds. After Docker failure, check for leftover containers
by label `org.gascity.publisher.pid` or `org.gascity.oracle.pid`.

## Local canaries

The test suite requires Python 3.11 or newer.

```sh
CATALOG_PUBLISHER_DOCKER=1 python3 -B -m unittest discover -s infra/tests -p test_catalog_publisher.py -v
```

The suite uses temporary repositories, a local bare fork, mock GitHub responses
and synthetic input. It never requests credentials or contacts GitHub. Omit
`CATALOG_PUBLISHER_DOCKER=1` to skip real scanner, Go and oracle cases.
