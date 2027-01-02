# Catalog publisher

This host-only command checks an exported bundle and can open one cross-fork
PR. **It does not run a live integration queue, select work or access a factory
volume.** It has two fixed targets in `catalog.py`, chosen by the seed commit
you pass as the base:

| Seed (`base`) | Upstream | Fork | Use |
| --- | --- | --- | --- |
| `2aff2b21b6a5fb9d9b192013db169ab83738b9b6` | `mikkel250/gascity-catalog-pilot` (ID `1504823644`) | `mikkel250-alt/gascity-catalog-pilot` (ID `1516844442`) | A factory batch |
| `4fd72401957fad4bdd7677ab994d378e644ce267` | `mikkel250/gascity-bootstrap-rehearsal-20261220212555-477a79` (ID `1504844954`) | same name under `mikkel250-alt` (ID `1504879255`) | Disposable rehearsal |

Any other base is `wrong_base`. No remote, repository, branch, identity or
credential option exists. Both `main` refs must still point to the seed, so
each target can take batches only until its first PR merges.

## Check a Catalog batch without GitHub

Use a trusted host with Git, Python 3.11 or newer, and a local Docker daemon
with the pinned Gitleaks and Go images in `catalog.py` already cached. The
operator supplies every input; none comes from a worker report or the factory
volume:

- a full-history [export](../oracle/README.md#export-from-an-existing-snapshot)
  of at most 16 MiB and its expected SHA-256;
- the accepted schema 2 plan and its SHA-256, as accepted by the
  [planner's checks](../planner/README.md);
- the [approved chain](#approved-chain) for that plan;
- the [lineage verdict](#lineage-verdict) for this candidate;
- the factory run ID;
- a suite file and its approved SHA-256, following the
  [oracle format](../oracle/README.md).

```sh
base=2aff2b21b6a5fb9d9b192013db169ab83738b9b6
python3 -I infra/publisher/catalog.py --bundle-sha256 "$bundle_sha256" \
  --suite-sha256 "$approved_suite_sha256" \
  --plan "$plan" --plan-sha256 "$plan_sha256" --chain "$chain" \
  --lineage "$lineage" --run-id "$run_id" \
  "$bundle" "$suite" "$base" "$candidate"
```

The suite may be the held-out suite. The publisher takes it by path and passes
the path and `--suite-sha256` to the [oracle](../oracle/README.md). It never
opens, copies, prints or logs the file, and the receipt holds only the digest
and pass count. Add `--expect-base-pass` only for an approved
behavior-preserving change. Every oracle refusal is reported here as
`oracle_failed`; run the oracle directly for its reason.

The command stages the bundle privately, checks its digest, imports it into a
clean bare Git repository and checks object integrity. It never rebases or
creates commits. Then, in order:

- **Plan.** The plan's bytes must match `--plan-sha256` (`plan_mismatch`). It
  must be schema 2, `ready`, on this base, with five to eight beads; each bead
  owns root-level files and exactly one new `*_test.go` file. A nested path, a
  path the planner [always protects](../planner/README.md), a seed test file,
  `publisher_control_test.go` or more than 24 paths in all is `invalid_plan`.
  The publisher does not repeat the planner's other checks.
- **Approved chain.** The commit list comes only from the chain
  (`invalid_approval`); `--approved` is refused here. The bundle's history from
  the seed to the candidate must be exactly those commits, each on the one
  before (`unapproved_history`).
- **Trees.** Every tree may hold only the seed's files and the plan's files
  and test files (`unsupported_tree`). A seed file that no bead owns (`go.mod`
  and `main_test.go` under the current plan) must keep the seed's bytes in every
  tree. The tip must have every seed file and every bead's test file
  (`incomplete_fixture`). Only regular `100644` files are accepted. Raw commits
  and files must each be nonempty, at most 64 KiB, and printable ASCII plus tab,
  CR or LF.
- **Lineage.** The verdict must be a pass for this base, candidate, tree, plan
  hash, bundle hash and the chain's exact bead, stage and commit list
  (`lineage_required`, `lineage_failed`, `lineage_mismatch`). The publisher
  does not judge commits one by one; the [lineage verifier](#lineage-verdict)
  does.
- **Secrets.** A pinned Gitleaks container scans each distinct raw commit
  (including metadata and messages), path and blob in every outgoing tree as a
  separate stdin input. Candidate configuration and inline exceptions cannot
  suppress it. A pass requires empty JSON findings, exact byte counts and
  successful exits. The publisher's own rules in `secret_rules.py` then refuse
  URL credentials (`scheme://user:password@`), Cursor API keys (`crsr_…` as
  [documented](https://cursor.com/docs/api), and the older `key_` plus 64 hex
  digits), and any unlabelled run of 32 or more token characters that looks
  random, or holds 32 consecutive characters that do. The only exemptions are
  this run's verified Git IDs: the seed, the approved commits and their trees,
  each as a whole run. These rules only add refusals. The run ID, the profile
  name and the bead IDs go through the same scan before any of them reaches the
  receipt or a PR; a refusal does not repeat the value. All are `secret_found`.
- **Tests.** A publisher-owned Go parser reads every `*_test.go` file in a
  separate sandbox without running candidate code. Each file must declare at
  least one top-level test, with 1–256 distinct names in all; `TestMain` is
  refused. One fresh Go container then checks `gofmt` on every Go file and runs
  uncached `go test` twice: on the exact tip, and on the tip plus a control
  test with a random name that fails with a random message. The first run must
  exit zero, report a run then a pass for every listed test, no failure or
  skip, and end in a package pass. The second must exit 1 with the same passes
  and exactly one failure: the control test, with its message. A candidate that
  prints its own passing events and exits therefore also hides the control
  failure and is refused (`integration_failed`). The control test's message
  also lists every `test.` flag set in the test binary, and the publisher
  refuses any but the four `go test` sets itself (`count`, `paniconexit0`,
  `timeout`, `v`). A candidate that gives its own binary `-test.skip`,
  `-test.run` or `-test.list`, through `os.Args` or the `flag` package, to
  leave a failing test or subtest out is therefore refused too. These
  containers have no network, credentials or host mounts.
- **Oracle.** Only a nonempty pass matching the base, candidate, tree, suite
  digest and `--expect-base-pass` choice qualifies. `state: checked` stops here.

Limits of these checks:

- Candidate code runs inside the test binary, so no check made there can be
  complete. Code written to read the control test's source, to rewrite the
  binary's own output, or to hide a flag from the `flag` package can still
  forge both runs. A passing report cannot prove test
  quality; the factory's red and green gates and the lineage verifier enforce
  test-first order, and the oracle decides behavior.
- The opaque-string rule is a heuristic. A long identifier measures the same
  entropy as a random token, so a run must also be at least one-eighth digits or
  mostly outside three-letter same-case words. `/`, `_` and `-` count as token
  characters, so a token joins the URL path or identifier beside it; the rule
  therefore judges every 32 consecutive characters of a longer run as well as
  the whole run. Measured on 3,000 generated 32-character tokens of each kind,
  alone, after a URL path and after an identifier, it refuses all hex, 95 to
  97% of base62 and base64, about 88% of base32, 53 to 65% of mixed-case
  letters-only tokens and none in a single case. A secret split across strings
  or lines is not detected. Human review covers both.
- The same rule can refuse ordinary text: any 32 consecutive token characters
  with four or more digits, such as a path that contains a date or a port
  number, or a run ID of that length. On this repository's rehearsal fixtures it flags no Go file, but
  three other files for such a path. It flags none of this repository's 260
  ordinary commit messages, and 17 of its 109 merge commits, which name a
  branch path; a batch cannot contain a merge.
- The factory's own gates do not apply the publisher's added secret rules, so
  a batch can pass them and be refused here.

### Approved chain

The operator's record of which commits were approved, written from the factory's
accepted gate results and held outside the worker container. Exactly these keys:

```json
{"schema": 1, "base": "<seed SHA>", "plan_sha256": "<64 hex>",
 "profile": "<profile name>", "config_sha256": "<64 hex>",
 "commits": [{"bead": "C1", "stage": "red", "commit": "<SHA>"},
             {"bead": "C1", "stage": "green", "commit": "<SHA>"}]}
```

`commits` is oldest first: one `red` then one `green` entry for every plan
bead, each bead once, ending at the candidate. At most 16 commits.

### Lineage verdict

Written by the host lineage verifier (gate audit A2) for one bundle and plan.
The publisher reads `schema` (1), `reason` (`pass`), `base`, `candidate`,
`plan_sha256`, `bundle_sha256`, `tree` and `commits`, whose entries carry
`bead`, `stage` and `commit` in the chain's order. It ignores other keys.

## Rehearsal target

The disposable rehearsal keeps its original form: repeat `--approved` once per
outgoing commit (one to sixteen), oldest first, ending at the candidate, and
pass no plan, chain, lineage or run ID. Mixing the two forms is
`invalid_arguments`. Use only public synthetic cases in a private `0600` suite
file here.

```sh
base=4fd72401957fad4bdd7677ab994d378e644ce267
python3 -I infra/publisher/catalog.py --bundle-sha256 "$bundle_sha256" \
  --suite-sha256 "$approved_suite_sha256" \
  --approved "$first" --approved "$candidate" \
  "$bundle" "$suite" "$base" "$candidate"
```

Each tree must preserve `README.md` and may add only `go.mod`, `main.go` and
`main_test.go`. All four are required at the tip. `synthetic-canary.txt` is
allowed **only** in earlier trees for the deletion canary. This fixture's base
has no Go program, so the oracle's base check passes with any suite. Every
other check above applies.

## Publication

Add `--publish` to the same command, only when authorized. It repeats the
checks before requesting the `mikkel250-alt` login from `gh`. It verifies the
account (ID `371598472`), repository IDs, fork parent, permissions and base
refs. The same credential authenticates GitHub API and HTTPS Git; it never
switches the active `gh` account. It pushes the literal candidate SHA to one
new fork branch with a create-only lease, verifies that ref, and opens
one PR against upstream `main` with maintainer edits off. It checks both main
refs and reads back the open, unmerged PR and exact head. There is no merge,
update, delete or retry operation.

For the Catalog target:

- The fork was created on December 29, 2026 (ID `1516844442`, ruleset `30806251`).
  Without an ID recorded in `catalog.py`, `--publish` is
  refused as `fork_not_provisioned` before any credential is requested.
- The branch is `catalog-batch-<candidate SHA>`, so one batch has one branch
  name. Before any push the publisher reads every PR GitHub lists for that
  name, open, closed or merged, whether or not the branch still exists
  (`pr_history_unverified` if it cannot). A batch with an earlier PR whose
  branch is gone is `already_published`.
- If the branch already exists, an earlier run published this batch,
  and this run pushes nothing and opens nothing. It repeats every check. With
  the branch at the candidate and exactly one PR that passes the same read-back
  as a new one and describes this run, the receipt is `open_pr` with
  `existing: true` and that PR's number and URL. Otherwise it is a refusal with
  `existing: true`: `branch_exists` when GitHub lists no PR for the branch,
  `head_mismatch` when the branch is another commit, `pr_mismatch` for a closed,
  merged, changed or second PR, `provenance_mismatch` when the PR describes
  another run. A PR describes this run when its title is the one this run would
  write and its body has the same provenance lines: run ID, profile, config and
  plan hashes, base, candidate, oracle count, the `--expect-base-pass` notice
  and one row per bead. Those are recognised however they are spaced, bulleted
  or backticked, and a second or differing one is refused. Other text in the
  body may have been edited or added.
  The body does not name the suite, so this cannot tell two suites with the same
  case count apart. The publisher never opens a PR on a branch it did not
  create in the same run; the owner reconciles those. The rehearsal target
  keeps a random branch name.
- Before the push, and again after it and before opening the PR, the publisher
  reads the rules GitHub applies to that branch
  and each ruleset behind them. It needs an `update` and a `deletion` rule, no
  `creation` rule, no fork-sync exception, and for each ruleset: active,
  defined on the fork itself, an empty bypass list, and no bypass for the
  publishing account. Anything else, including a missing ruleset or a field
  GitHub does not show, is `ruleset_unverified`; a request that fails for
  another reason is `transport_error`. The publisher never changes a ruleset.
- The PR body lists the run ID, profile, config and plan hashes, base and
  candidate, the oracle pass count, each bead's test and implementation commits
  with its risk rating and flags, and the items that need human review. Those
  say so when the oracle ran with `--expect-base-pass`. Every
  value comes from the validated inputs. It holds no local path, log or
  candidate text. Risk flags are computed from the plan's paths and bead links
  with the planner's rules. The publisher matches a read symbol by name instead
  of parsing Go, so it can flag a bead `public-interface` where the planner
  would not, never the reverse.

The ruleset stops other writers and mistakes. The fork's owner account can
still change or remove it, and that is the account the publisher uses.

GitHub opens the PR by branch name, not by commit SHA. Without the ruleset, a
separate fork writer could move the branch before GitHub opens the PR or after
the publisher checks it. This does not change upstream `main` or merge the PR.
The disposable rehearsal accepts this risk; readback rejects a mismatch it
sees but does not lock the branch or prevent the PR from opening.

### Owner procedure: create the Catalog fork and its ruleset

The owner runs this once, or approves each step. The publisher and the agents
do not.

1. Signed in as `mikkel250-alt`, fork `mikkel250/gascity-catalog-pilot` with
   the same name, default branch only. Leave fork `main` at the seed commit.
2. On the fork, create the branch ruleset. Do not restrict creation and add no
   bypass actor:

   ```sh
   gh api --method POST repos/mikkel250-alt/gascity-catalog-pilot/rulesets --input - <<'EOF'
   {"name": "catalog-batch branches are create-only", "target": "branch",
    "enforcement": "active", "bypass_actors": [],
    "conditions": {"ref_name": {"include": ["refs/heads/catalog-batch-*"], "exclude": []}},
    "rules": [{"type": "update", "parameters": {"update_allows_fetch_and_merge": false}},
              {"type": "deletion"}]}
   EOF
   ```

3. Confirm what a new branch would get, then read the fork's ID:

   ```sh
   gh api 'repos/mikkel250-alt/gascity-catalog-pilot/rules/branches/catalog-batch-check?per_page=100'
   gh api repos/mikkel250-alt/gascity-catalog-pilot --jq .id
   ```

   The first command should list one `update` and one `deletion` rule from this
   repository and nothing of type `creation`.
4. Record the ID as `fork_id` in the `CATALOG` entry of `catalog.py` in an
   owner-merge PR. Publication stays refused until that merges.

## Receipts

Except for help, stdout is a JSON receipt. Exit `0` means `checked` or
`open_pr`; exit `3` means refusal or failure. **Do not retry blindly.**
`not_published` precedes any push. On timeout or interruption the publisher
kills the outstanding Git push process group, including its HTTPS helpers.
`push_unconfirmed` means the branch may still exist on GitHub even after local
cleanup. `branch_created` means the push succeeded but PR creation was not
attempted; a `ruleset_unverified` refusal at the second check reports this
state and leaves the branch in place. `pr_unconfirmed` means the PR may already
exist. `existing: true` means an earlier run created the branch and this run
wrote nothing. Reconcile the reported fork, branch, candidate and PR number (if
present) on GitHub before any retry. GitHub takes a base branch name, not a
base SHA, when opening a PR. If `main` moved during creation, the publisher
refuses to certify the PR but cannot prevent it from opening. The owner must
close any such PR without merging and account for the fork branch before
authorizing a retry. If killed without a receipt, inspect recent
`catalog-batch-*` or `synthetic-*` branches and PRs first. If a receipt reports
`cleanup_failed`, check the named `helper` after the Docker daemon responds.
After Docker failure, check for leftover containers by label
`org.gascity.publisher.pid` or `org.gascity.oracle.pid`.

## Local canaries

The test suite requires Python 3.11 or newer.

```sh
CATALOG_PUBLISHER_DOCKER=1 python3 -B -m unittest discover -s infra/tests -p test_catalog_publisher.py -v
```

The suite uses temporary repositories, a local bare fork, mock GitHub responses
and synthetic input, with fixture plans, chains and lineage verdicts. It never
requests credentials or contacts GitHub. Omit `CATALOG_PUBLISHER_DOCKER=1` to
skip real scanner, Go and oracle cases.

## Stockroom publisher

`stockroom.py` uses the same host, pinned bundle reader, secret scanner and
GitHub checks as Catalog. It never runs candidate code or a held-out oracle.
Use the operator's files, never copies from a worker. `--repo` is a trusted
local Git repository containing the real `--base` commit (use Git with
`--no-lazy-fetch`). The plan and chain name the run's parentless seed,
which may be a different commit but must have that exact tree.

```sh
python3 -I infra/publisher/stockroom.py --check-only \
  --target mikkel250/gascity-stockroom-pilot --repo "$repo" --base "$base" \
  --run-id "$run" --bundle "$bundle" --plan "$plan" --chain "$chain" \
  --lineage "$lineage" --review "$review"
```

For a fixed candidate add all five options: `--fix-run-id`, `--fix-bundle`,
`--fix-plan`, `--fix-chain` and `--fix-lineage`, each with the fix run's own
value. Its seed tree must be the first candidate's tree. Both runs must have an
[approved chain](#approved-chain) and a [lineage pass](../lineage/README.md)
for the exact plan, bundle, commits, tree and Stockroom command comparisons.
The publisher checks file scope at every step, then changes only the parent
header of each commit. It scans raw commits, paths and blobs across the full
outgoing history, including intermediate versions. The same [scanner
limits](#check-a-catalog-batch-without-github) apply.

`--review` is the trusted host's schema 1 outcome. It binds the original run ID,
seed (`base`), candidate, spec, plan and bundle digests and, for `fixed`, the
same values for `fix` (`seed` instead of `base`). `clean` needs every expected
packet reviewed with `no_changes_requested` and no fix. `fixed` needs a complete
first review, a positive fixed count and every expected recheck packet reviewed
with `no_changes_requested`. Packet names must be unique within each review.
The publisher checks these records, not the underlying findings or model text.
Only run identifiers, hashes, bead identifiers, outcome and counts go into the
host-written PR, with a notice that no held-out oracle was run.

`--check-only` prints the proposed head, branch, title and body without any
GitHub access. Replace it with `--publish` to open the PR once configured.
The [receipt states](#receipts) are the same as Catalog's. A repeat looks up
`stockroom-<grafted head SHA>` and certifies the original PR only if its title
and whole body still match (CRLF allowed). It never repairs or replaces a PR.

Only `factory-run --merge` continues past publication. It checks the recorded
PR and head against GitHub, requires a non-draft PR to `main`, and refuses
if `main` moved. It reads only checks and statuses already present on that
head in the upstream and fork. It waits up to ten minutes for unfinished ones,
then pauses. All must succeed except a completed `skipped` check from the
`coderabbitai` app, which can mean no review took place.

The host uses the `mikkel250` login for a merge commit pinned to that head.
It verifies both parents, the published tree and that upstream `main` contains
the merge. Then `mikkel250-alt` fast-forwards fork `main` to the current upstream
tip and verifies it. After an interruption, `factory-run resume ID` checks
for that exact merge before trying again. Only the Stockroom pilot is on the
`MERGEABLE` list; a new target needs the owner's approval.

### Owner setup

Approved by the owner and done on January 1, 2027. To repeat it for another pair:

1. Create public `mikkel250/gascity-stockroom-pilot` with `main` at
   `d7b47a5d79910278d00c9fbb4055224a335f8d79`, and its same-name fork under
   `mikkel250-alt` (account ID `371598472`). That account must have push access
   on the fork but **not** upstream. Publishing uses only its `gh` login. For
   `--merge`, also sign in to `gh` as `mikkel250` on the host.
2. As `mikkel250-alt`, create one active branch ruleset on the fork:

   ```sh
   gh api --method POST repos/mikkel250-alt/gascity-stockroom-pilot/rulesets --input - <<'EOF'
   {"name":"stockroom branches are create-only","target":"branch",
    "enforcement":"active","bypass_actors":[],
    "conditions":{"ref_name":{"include":["refs/heads/stockroom-*"],"exclude":[]}},
    "rules":[{"type":"update","parameters":{"update_allows_fetch_and_merge":false}},
             {"type":"deletion"}]}
   EOF
   ```

3. Record `REPOSITORY` (name only), `UPSTREAM_ID` and `FORK_ID` from those
   repositories in `stockroom.py` through an owner-approved change. With any of them unset,
   `--publish` refuses `target_not_configured` before requesting credentials.
   After any human merge, sync fork `main` before the next run. Both refs must
   match `--base`; candidates from another seed tree cannot be published.

Offline tests: `python3 -B -m unittest infra.tests.test_stockroom_publisher`.
