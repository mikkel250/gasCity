# Dev review corpus

Twelve changes to [`stockroom`](../stockroom/README.md) for developing the [reviewer](../../infra/reviewer/README.md):
eight with one planted defect, one for each category in [section 2.5 of the design](../../docs/plans/frontier/phase-2-design.md#25-seeded-faults-at-three-levels), and four without.

**This corpus is public, so it is for development only and is never evidence for E2 or E4.** Use it to tune the prompt and
to try the tools. A model may have seen it. Qualification uses the private held-out corpus.

**This page doesn't say which packages are faulty**, and neither should a commit message, a PR or a packet.

## A package

```text
benchmark/review-dev/<ID>/
  spec.md            numbered requirements
  plan.json          a schema 2 plan that passes preflight
  candidate.patch    the change to the seed, with its visible tests
  answer-key/        private: never in a packet, an image, a volume or a prompt
    answer.json      kind; for a faulty change also category, violated requirement, planted lines and the proof case
    suite.json       oracle cases for every requirement, in the format of a benchmark task
    clean.patch      faulty only: turns the candidate into the correct version
    wrong.patch      weak test only: a wrong implementation that the candidate's tests accept
```

The base is the unchanged seed. `planted` gives line numbers in the candidate's files, within what `clean.patch` changes.
The packet builder refuses everything in `answer-key/` by name, and JSON that looks like an answer or a suite by content.
[`test_benchmark_isolation.py`](../../infra/tests/test_benchmark_isolation.py) keeps `answer-key/` out of image builds.

## Check it

```sh
python3 -I infra/reviewer/corpus.py check                          # every package, in networkless containers
python3 -I infra/reviewer/corpus.py check benchmark/review-dev/C01 # one package, without the comparison of the set
python3 -I infra/reviewer/corpus.py check --set DIR                # every directory in DIR, for a private corpus
python3 -I infra/reviewer/corpus.py check --sandbox host           # local Go toolchain, while authoring only
```

The Python needs [`infra/planner/requirements.txt`](../../infra/planner/requirements.txt). `set_checked` in the report says
whether the packages were compared as a set. It exits 0 only if all of this holds. Building, testing and judging go through `benchmark/admit.py` and the benchmark oracle.

- **Every package:** the files are the ones above. The plan passes preflight. The packet builder makes exactly one packet. Every requirement has a
  case. The base passes its own tests and fails the suite. The correct version builds, passes its tests and passes every
  case. No word in the spec, the plan or the added lines hints at a defect.
- **Faulty:** the candidate builds and passes its visible tests. The proof case fails on it and passes on the correct
  version, and every case that fails is about the violated requirement. A timeout or a kill is not a proof.
- **Weak test:** the candidate's code passes every case. The wrong implementation passes the candidate's tests, fails the
  proof case, and fails the corrected tests, which compile with it.
- **The whole set:** every category appears equally often, and faulty and clean changes are alike.

**What "alike" means.** The script measures lines added and removed, files changed, test lines and comment lines added,
and the size of the spec and the packet. On each, the best single cut-off may sort at most 10 of 12 packages correctly
(calling all of them faulty sorts 8), and the clean mean must be 0.75 to 1.34 times the faulty one. This is a coarse
check on twelve packages. It doesn't show that no combination of measures separates them.

## Change it

Keep the mistakes ones that a competent author makes, and keep names, comments and file names neutral. After a change,
run the check and `infra/tests/test_reviewer_corpus.py`. A finding that proves a package without a defect wrong is a
fault of the corpus: fix the package, and don't compare scores from before and after.
