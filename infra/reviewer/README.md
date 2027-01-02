# Reviewer runner

Host-side tools for the Phase 2 reviewer ([design, section 4](../../docs/plans/frontier/phase-2-design.md#4-reviewer-contract)). A candidate and its spec go in; a validated findings file with a computed verdict comes out. The model reports; a script decides. A failure is never reported as a clean review.

Review is not enabled in any profile, and nothing here is a factory gate.

| File | Purpose |
|---|---|
| `packet.py` | Builds review packets from the spec, the plan, and clean exports of the base and candidate |
| `review.py` | Runs one packet through the selected model in a disposable container, then computes the verdict |
| `findings.py` | Validates the model's answer and applies the section 4.4 steps |
| `repro.py` | The interface to the oracle sandbox for `repro`, and the command that serves it |
| `corpus.py` | Checks a review corpus, and prepares one of its packets for a review |
| `corpus_score.py` | Scores a review of a corpus package (section 4.6) |
| `review_steps.py` | Reviews a collected candidate, plans a fix and rechecks the collected fix for `factory-run` |
| `fix_round.py` | Applies the offline P8 rules to reviews, planner answers and repro results |
| `calls.py` | Records model calls before launch and after cleanup, and recovers calls on a repeat |
| `fix_planner.py` | Plans one stockroom fix with the image's planner profile and `fix-planner-prompt-v1.txt` |
| `prompt-v1.txt`, `prompt-v2.txt` | The section 4.2 prompt and the current arm, which explicitly forbids tools and preambles |
| `findings-schema-v1.txt` | The section 4.3 schema that fills `{SCHEMA}` |

Use Python 3.11 or newer. Only the standard library is needed for review. Fix planning also needs [planner dependencies](../planner/requirements.txt). The corpus scripts also need Git and, for the sandbox, Docker.

## Build a packet

```sh
python3 -I infra/reviewer/packet.py --spec "$task/spec.md" --plan "$task/plan.json" \
  --base "$base_export" --candidate "$candidate_export" --output "$private/packets"
```

`--base` and `--candidate` are clean exports of the two commits: directories of regular files, with no `.git`, links or special files. The caller must verify that each export is the commit it claims. `--output` must not exist yet and must be outside this checkout; it is created with mode `0700`.

The command prints one JSON line. Exit 0 is `built`, 2 is `cannot_review` (a human must look), 3 is `refused`. Nothing is written unless it exits 0.

A packet holds `spec.md`; each bead's ID, title, criteria, `files` and `test_files` from the plan; one numbered diff per changed file; the full text of every changed file at the candidate; the plan's test files; and the unchanged files the plan lists under `reads`. A change to a file's executable bit is a change, shown as mode lines in its diff. A `reads` path that neither tree has is refused (`missing_read_file`). It holds nothing else from the plan: no `traps`, `keep` or `red`.

- **Size.** The text sent to the model is at most 96 KiB. A larger change is split into one packet per bead (`packet-<bead>.json`). If one bead is still too large, or a changed file belongs to no bead, or a bead changed none of its files, the result is `cannot_review`. Nothing is ever cut. A file with very many repeated lines gets a diff that is complete but may not be the shortest.
- **Forbidden inputs.** Gate files, oracle files, transcripts and other reviews are refused by name or by recognizable JSON shape, including nested objects and JSON lines. Both sides of a change are checked. The public plan view is the only allowed JSON document; unrecognized or malformed JSON-shaped content is refused as `unclassified_content`, even under a neutral filename. Names include a corpus package's `answer-key/` and its files.
- **Go source.** In Go, a brace before a quote is ordinary (`[]string{"a", "b"}`). So a `.go` file is refused by key names instead: two keys of an oracle case, or those of a corpus answer, a task record, a gate record or a transcript, anywhere in the file, quoted and before a colon. The JSON may be cut off, escaped or split over lines. Other JSON in Go passes, and a Go map with such keys is refused too. The file must have its `package` clause before any JSON, or the strict rule applies. Both sides of a `.go` diff get the same rule.
- **Limits of this guard.** It does not identify protected facts retyped as source or prose; the operator must keep such material out of all packet inputs. An unchanged file that the plan does not name is neither refused nor included.
- **Same inputs, same bytes.** A packet is canonical JSON. `review.py` refuses one that is not in that form, such as a reformatted one. It does not detect an edit that keeps the form; compare `packet_sha256` with the hash `packet.py` printed.

## Review a packet

For Cursor Auto on the subscription login:

```sh
python3 -I infra/reviewer/review.py \
  --image "$image_id" --login-volume "$compose_project"_city-home \
  --model auto --reported-model Auto --timeout 900 \
  --repro-command "$sandbox_argv_json" --output "$private/review-1" "$private/packets/packet.json"
```

The argument of `--repro-command` comes from [the `repro` sandbox](#the-repro-sandbox). Take `--image` from the factory record as `sha256:<id>` or `name@sha256:<digest>`; a tag is refused. `--output` must be a new directory outside this checkout, because the raw stream repeats the packet. `--timeout` defaults to 300 seconds per model call. Use `--no-repro` instead of `--repro-command` to record each `repro` as not run.

Each call starts one `docker run --rm --read-only` container, following [the isolated pattern](../../FACTORY_SETUP.md#optional-review-a-completed-pilot-without-rerunning-it). It mounts the prompt file and the CLI login file, both read-only, and nothing else: no `city-data`, no home volume, no Docker socket. Empty read-only mounts cover `/opt/factory` and `/usr/local/bin`. The call is `cursor-agent --print --mode ask --model <slug> --output-format stream-json --trust`, with no resumed session. The container is removed by name afterwards, including after a timeout or an interrupt.

The command prints one JSON line and writes `findings.json`, `version-stderr.txt` for the CLI version probe, and `stream-<n>.jsonl` and `stderr-<n>.txt` for each call to the output directory.

| Exit | Status | Meaning |
|---:|---|---|
| 0 | `reviewed` | Verdict `no_changes_requested` |
| 1 | `reviewed` | Verdict `request_changes`: a P0, or a P1 with confidence of at least 75, survived |
| 2 | `cannot_review` | The packet is too large, the reviewer declined, or `unresolved_requirement`: nothing requests changes and either every requirement is `not_shown` or a `not_met` requirement has no standing finding. Flag for a human |
| 3 | `review_failed` | No usable answer. `reason` says why |
| 4 | `review_failed`, `stop: true` | Stop the whole run and keep the evidence: do not rerun or try another model |

A failed review has `verdict: null` and no `findings` or `coverage`. A failed or interrupted write leaves no `findings.json`. An `unresolved_requirement` result also has `verdict: null`, but keeps both, with `unresolved_requirements`, for the person who looks.

| Reason | Exit | Cause |
|---|---:|---|
| `timeout`, `cli_exit`, `cli_error` | 3 | The call timed out, exited nonzero, or reported an error result |
| `model_missing` | 3 | The stream names no other model, but does not report the expected one exactly once |
| `tool_used` | 3 | Only packet-local read, glob, grep or list calls and Cursor tool description requests are tolerated. Each attempt records tool events in `tool_calls`. This detects usage, not prevention |
| `invalid_output`, `incomplete_coverage` | 3 | Two answers in a row were not valid, or did not cover every requirement exactly once |
| `repro_failed` | 3 | The sandbox gave no answer for a `repro`; `detail` explains why without copying sandbox output |
| `internal_error` | 3 | The runner itself crashed or could not write `findings.json`; a call may already have been made |
| `cli_version_unavailable`, `invalid_packet`, `gate_file`, `oracle_file`, `transcript`, `unclassified_content`, `invalid_arguments` | 3 | Nothing was sent to the model |
| `infra_error` | 3 | A host file or process error; a call may already have been made (see `attempts`) |
| `provider_error` | 4 | Quota, rate limit, billing or model unavailable |
| `model_mismatch` | 4 | A model other than `--reported-model` answered (Auto accepts any single nonblank model name) |
| `api_key_route` | 4 | An init event did not report `apiKeySource: login` |
| `cli_error` with `stop: true` | 4 | A duplicate JSON key in a CLI event makes the stream ambiguous |
| `cleanup_failed` | 4 | A container may still be running; `detail` names it |
| `interrupted` | 4 | The runner received a stop signal; any failed container cleanup is reported as `cleanup_failed` instead |

`provider_error` and `model_mismatch` are judged before `timeout` and `cli_exit`. The quota and model wording is searched in stderr, in stdout lines that are not events, in every event except `system`/`init` and those that can quote the packet (`user`, `assistant`, `thinking`, and tool events), and in a result text that does not read as a review.

The answer is the last assistant message before a successful result, not the result text that joins all messages. Only invalid output earns a rerun, once, with the same prompt. Both calls' tokens are counted. `tokens` is `null` when any call reported none, so a total never leaves a call out.

`findings.json` records the packet hash, prompt hash, slug, CLI version, expected and reported model, tokens, duration, timeout, and one entry per call with its raw stream path. For a completed review it adds the reviewer's `coverage`, the `verdict`, `counts`, and every finding with:

- `quote_found`: whether the quote is an exact substring of the named packet file. If not, the finding is dropped: `disposition` is `declined` with reason `quote_not_in_packet`.
- `repro_result`: `reproduced`, `not_reproduced`, `no_build`, `not_run`, or `null` when there is no `repro` or the finding was dropped. A `not_reproduced` finding becomes `advisory`.
- `fix_complexity`: `Routine` is raised to `Complex` when `specific_fix` is empty. `fix_complexity_reported` keeps the original.
- `disposition`: P2 and P3 are `advisory`. A surviving P0 or P1 is `pending` until the fix round (P8) records its final state. A P1 below 75 confidence ends as `advisory`.

Reproduction shows what the code does. Whether the stated expectation follows from the spec still needs triage.

## The `repro` sandbox

`--repro-command` is a JSON array: a command already bound to one candidate. It reads `{"schema": 1, "cases": [...]}` on stdin, where each case is in the oracle's case format plus an `id`, and prints `{"schema": 1, "results": {"<id>": "match" | "differ"}}`. `match` means the candidate produced exactly the stated exit status and output, so the claimed failure did not happen. Exit 1 with exactly `{"schema":1,"result":"fail","reason":"build_failed"}` gives `no_build` for each case. The finding can still request changes, but cannot become a bead. A candidate timeout or kill is `differ`; a sandbox timeout or kill, any other failed exit or an incomplete verdict fails the review.

The [benchmark oracle](../oracle/README.md#reviewer-reproductions) implements it. `bench_command` in `repro.py` gives the command for one candidate commit in a Git bundle:

```sh
["python3", "-I", "-B", "infra/oracle/bench.py", "repro", "<bundle>", "<base SHA>", "<candidate SHA>"]
```

Use absolute paths. For a corpus package, `corpus.py prepare` writes this command. Most tests use `infra/tests/reviewer/fake-sandbox`.

## The dev review corpus

[`benchmark/review-dev/`](../../benchmark/review-dev/README.md) has 8 faulty and 4 clean changes. **It is public: develop with it, but never use it as evidence for E2 or E4.** Its page describes a package and what `corpus.py check` proves. To review a package and score the result:

```sh
python3 -I infra/reviewer/corpus.py prepare benchmark/review-dev/C01 "$private/C01"
python3 -I infra/reviewer/review.py ... --repro-command "$(cat "$private/C01/repro-command.json")" \
  --output "$private/C01-review" "$private/C01/packet.json"
python3 -I infra/reviewer/corpus_score.py review benchmark/review-dev/C01 \
  "$private/C01-review/findings.json" "$private/C01-receipt.json"
python3 -I infra/reviewer/corpus_score.py summary "$private"/*-receipt.json
```

`prepare` writes `packet.json`, a bundle of the base and the candidate, and `repro-command.json`. Nothing from the answer key goes in.

The score follows section 4.6. A finding whose quote is not in the packet is dropped and can't catch anything.

| Finding | Counts as |
|---|---|
| Its `repro` gives a wrong exit status or output on the faulty version and passes on the correct one. The scorer runs both itself in the benchmark oracle | caught |
| It has no `repro`, and names the violated requirement and a line within three of the planted change | caught |
| Anything else, such as a `repro` that shows something different, or that timed out or was killed on either version | open: a person decides |

| Outcome | Package | Meaning |
|---|---|---|
| `caught`, `missed` | faulty | A finding describes the planted defect, or none does |
| `needs_adjudication` | faulty | Nothing caught it, and a finding is open. The receipt lists the open findings without the model's name |
| `false_alarm`, `no_alarm` | clean | The verdict requests changes, or it does not |
| `failed_review` | both | The review gave no verdict, and no finding caught the defect. It is counted apart, never as `no_alarm` |

To decide open findings, write `{"schema": 1, "review_sha256": "<from the receipt>", "describes_the_defect": {"F1": true}}` with an answer for each, and score again to a new receipt with `--adjudication FILE`.

On a clean package, a finding with a `repro` that was not refuted is listed under `corpus_questions`. If it is right, the package is at fault and leaves the corpus for every arm.

**What a failed review counts as.** This follows from the reason that `review.py` gives. Any reason not listed, known or not, gives no event and needs a person.

| Reason | Event |
|---|---|
| `timeout`, `invalid_output`, `incomplete_coverage`, `tool_used`, `reviewer_declined`, `unresolved_requirement` | On a faulty packet, a miss. On a clean one, none |
| `repro_failed`, `cli_version_unavailable`, `infra_error`, `internal_error`, and `cli_exit` with status 125, 126 or 127 | `infra`, which allows one retry |
| `no_build` from a `repro` on a clean packet | `infra` (`repro_failed`, oracle), not a false alarm: every admitted version builds |
| `provider_error`, `model_mismatch` | `stop` |
| Any other review that stopped, such as `cleanup_failed` or `interrupted` | None. The first call may still be running |
| A record without this packet's hash, such as `packet_too_large` | None. Nothing shows that the reviewer got it |

**For the experiment runner.** `review` prints the `event` that [`experiment.py`](../pilot-telemetry/README.md#phase-2-experiments) records; add the `slot` to a `run` event. `corpus.py units` prints the unit metadata. Both work for a private corpus with the same layout outside this checkout. The ledger and the design don't fit in two places, and the scorer doesn't paper over them:

- **A clean packet whose review failed has no event.** The ledger takes only true or false for "changes requested", and false would call the failed review clean. This needs a decision before E2 is registered.
- **A package found to be at fault can't be removed.** The ledger requires 24 faulty and 12 clean packets and can only exclude a pair for infrastructure or contamination.

## One fix round (P8, R1 and R2)

[`fix_round.py`](fix_round.py) implements the [decision rules](../../docs/plans/frontier/review-fix-round.md#3-who-decides-and-by-what-rule). It makes no calls, starts no runs and stores no state.

1. `collect_review` takes one validated runner record per packet. `first/B2/F1` and `first/B3/F1` are different findings; `whole` names an unsplit packet. A request becomes fixable only with a differing repro, a requirement from that packet and encoded `given` and `expect` fields of at most 600 characters each. `repro_results` distinguishes a build failure from an unanswered command.
2. `check_answer` checks the planner's JSON, including quoted declines, and returns a `FixPlan`. For each assigned criterion it replaces the planner's example and requirement list with those of the findings. Other criteria keep their examples. The script follows references in each criterion’s requirements until it finds no new IDs. `cut_spec` copies just those requirement blocks and all surrounding text. The caller still runs both preflights on the new seed.
3. `repro_gaps` needs an answer for each assigned finding on the original candidate and every green commit of the graft. Only an empty list permits a recheck. `defects_text` is the limited view of the first review for that single packet.
4. `decide` returns the outcome, counting candidate, gaps and final dispositions. `carried` uses candidate commit IDs: a differing command is `confirmed`, an absent check or build failure is `not_checked`, and a match is omitted. Only `fixed` counts the graft.

`has_result` distinguishes a finished step from a missing result. A packet write failure is not a refused model answer. On `NoResult`, stop for a person without closing the round. A bad planner answer instead raises `ValueError` with the reason for the one retry.

### Calling the three host steps

Pass `Path` objects, a fresh `output` directory (empty or not yet created) outside the checkout, the Auto image ID and the login volume. The caller must have verified lineage for each run. Each function returns a dict with `outcome` and `reason`. A new try makes new calls.

```python
from infra.reviewer.review_steps import review, plan_fix, recheck

options = dict(image=image_id, login_volume=login_volume, timeout=900)
first = review(bundle, base, candidate, spec, plan, review_dir, run=run_id, **options)
# Only after fix_needed:
fix = plan_fix(review_dir, bundle, spec, fix_dir, **options)
# Only after ready and a second collected run:
last = recheck(review_dir, fix_dir, bundle, spec, fix_bundle, fix_candidate, output, run=fix_run_id, **options)
```

- `base` is the parentless seed of the original run. `clean` needs a complete review of every packet. An unfixable request (including one without a command) or a build failure gives `needs_person`, even alongside a fixable request. A refusal gives `cannot_review` or `review_failed`.
- `ready` gives `seed` (commit ID), `bundle`, `spec` and `plan` (paths as strings). Keep `planner-run.json` and `triage.json` with this try. `all_declined` and `fix_plan_failed` stop the run.
- Recheck runs assigned commands against the original candidate and every green commit of the fix. Its single packet shows the fix diff and the original spec, without earlier findings. A private copy of the fix plan names the original spec hash for this packet only. A gap or a new request gives `returned_to_planner`; an unusable or split recheck gives `recheck_failed`. Only `fixed` passes.
- `no_result` stops the current try. `reason` distinguishes a provider or login stop from an infrastructure fault. Do not retry an ordinary refusal as a missing result.
- Pass the publisher `outcome.json` from the `clean` or `fixed` try. It names both runs for a fix, binds the inputs and packet reviews by hash, and counts dispositions. The unsplit packet is `whole`. Each packet's `findings.json` lives under its name in that try.

### Recovering a call

The host APIs `review.review` and `fix_planner.plan` take a fresh, private output directory and a record with `attempts: []`. Each model call writes `call-N.start.json` before launch, binding the actual prompt hash, model, image, CLI version, timeout and container name. Only after removal does it publish `call-N.end.json`, binding that start record to the exit status (`null` for timeout), duration in milliseconds, and hashes of `stream-N.jsonl` and `stderr-N.txt`. A correction records the digest of the first call’s end, even when both prompts are identical. The review's top-level `prompt_sha256` still identifies the arm, not the filled prompt.

For an authorized repeat, pass **all** earlier try directories for this same step and packet in `previous`, oldest first. The round owner must check lineage, serialize attempts, record the repeat reason, and confirm prior processes and containers are gone first. Neither API decides whether to authorize a repeat. The standalone review CLI still takes a new output directory; it doesn't manage rounds.

Both runners revalidate the recorded streams and status, not a saved answer or outcome. A missing end gives no result. A mismatched input or damaged record stops recovery as `invalid_call_record`, rather than risking a second answer. Recovered calls have `replayed: true`; count them toward the two logical slots, not again toward cost. If the sandbox failed after a valid answer, only post-processing needs to run again. A refusal that earned a correction still occupies its slot.

### Planning a fix

`fix_planner.plan(first, spec, repo, candidate, output, record, image=..., login_volume=...)` takes an R1 `Review`, the original spec bytes, a local Git repository and the full accepted commit ID. It needs Git, Go and the planner's [Python dependencies](../planner/requirements.txt). The default timeout is 600 seconds per call. As in the planner runner, use an image ID, not a tag. Only a clean export of the commit, the spec, the schema and the login file are mounted. The prompt includes the fixable findings as JSON data, not the full review.

The return value is a checked `FixPlan`. A blocked plan has questions, and a plan that declines everything is `None` in its `plan` field. Both end planning without run inputs. For a ready plan both preflight modes must pass against the cut spec and the candidate tree. Only `seed.bundle` (a parentless commit of that tree), `spec.md` and `plan.json` may enter the run. `triage.json` and all call evidence stay on the host. A refused answer earns one correction with the exact check error as a JSON string. An image or version probe timeout is `setup_failed`, not a model timeout. The 96 KiB limit applies to each prompt including any correction; no input is truncated. On `calls.Failed`, use its `reason` and the logical attempt count with `fix_round.has_result`; an infrastructure failure is not a rejected plan.

## Tests

```sh
python3 -B -m unittest discover -s infra/tests -p 'test_reviewer*.py' -v
python3 -B -m unittest infra.tests.test_fix_round infra.tests.test_fix_planner -v
```

They use synthetic trees, the dev tasks and the dev corpus, a fake `docker` that plays the CLI (`infra/tests/reviewer/docker`), the planner runner’s fake CLI streams, and the fake sandbox. They call no model and read no login, and start no container unless `REVIEW_CORPUS_DOCKER=1` adds the real sandbox.

## Not built or not verified

- **Live reviews of the corpus.** No model has reviewed it, so how hard the planted defects are is unknown.
- **Resource defects.** The `repro` format has no memory limit and no generated input, so a defect that only shows in memory can be caught by requirement and line, or by a person, but not by a `repro`.
- **Real quota error.** The exact wording of a live quota stop is unverified.
- **Profile.** The 300-second timeout is the runner's default and is recorded in each findings file, not yet in a profile.
- **Context packs.** Unchanged files come from the plan's `reads`. Packs with excerpts (P4) are not read.
- **Reported model.** Outside Auto, `--reported-model` must match exactly, so a CLI update that renames the model fails every review until the operator updates it.
