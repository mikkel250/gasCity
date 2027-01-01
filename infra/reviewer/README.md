# Reviewer runner

Host-side tools for the Phase 2 reviewer ([design, section 4](../../docs/plans/frontier/phase-2-design.md#4-reviewer-contract)). A candidate and its spec go in; a validated findings file with a computed verdict comes out. The model reports; a script decides. A failure is never reported as a clean review.

Review is not enabled in any profile, and nothing here is a factory gate. No live review has been run with these tools.

| File | Purpose |
|---|---|
| `packet.py` | Builds review packets from the spec, the plan, and clean exports of the base and candidate |
| `review.py` | Runs one packet through a pinned model in a disposable container, then computes the verdict |
| `findings.py` | Validates the model's answer and applies the section 4.4 steps |
| `repro.py` | The interface to the oracle sandbox for `repro`, and the command that serves it |
| `corpus.py` | Checks a review corpus, and prepares one of its packets for a review |
| `corpus_score.py` | Scores a review of a corpus package (section 4.6) |
| `prompt-v1.txt` | The section 4.2 prompt, byte for byte. A changed prompt is a new file and a new arm |
| `findings-schema-v1.txt` | The section 4.3 schema that fills `{SCHEMA}` |

Use Python 3.11 or newer. Only the standard library is needed. The corpus scripts also need Git and, for the sandbox, Docker.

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
- **Go source.** In Go, a brace before a quote is ordinary (`[]string{"a", "b"}`), so a `.go` file is refused only for JSON that decodes as an oracle case, a corpus answer, a gate record or a transcript, wherever it is in the file. Damaged or unknown JSON in Go source passes; in every other file it is refused. The file must have its `package` clause before any JSON, or the strict rule applies. So it does to Go text over 192 KiB, which fits no packet. Go text that takes too long to rule out is refused.
- **Limits of this guard.** It does not identify protected facts retyped as source or prose; the operator must keep such material out of all packet inputs. An unchanged file that the plan does not name is neither refused nor included.
- **Same inputs, same bytes.** A packet is canonical JSON. `review.py` refuses one that is not in that form, such as a reformatted one. It does not detect an edit that keeps the form; compare `packet_sha256` with the hash `packet.py` printed.

## Review a packet

Documented, not yet run against a real CLI:

```sh
python3 -I infra/reviewer/review.py \
  --image "$image_id" --login-volume "$compose_project"_city-home \
  --model composer-2.5 --reported-model "$model_name_the_cli_reports" \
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
| `tool_used` | 3 | The stream reports tool activity. No tools are allowed; this detects usage, not prevention |
| `invalid_output`, `incomplete_coverage` | 3 | Two answers in a row were not valid, or did not cover every requirement exactly once |
| `repro_failed` | 3 | The sandbox gave no answer for a `repro`; `detail` explains why without copying sandbox output |
| `internal_error` | 3 | The runner itself crashed or could not write `findings.json`; a call may already have been made |
| `cli_version_unavailable`, `invalid_packet`, `gate_file`, `oracle_file`, `transcript`, `unclassified_content`, `invalid_arguments` | 3 | Nothing was sent to the model |
| `infra_error` | 3 | A host file or process error; a call may already have been made (see `attempts`) |
| `provider_error` | 4 | Quota, rate limit, billing or model unavailable |
| `model_mismatch` | 4 | Any `system`/`init` event reports a model other than `--reported-model` |
| `cleanup_failed` | 4 | A container may still be running; `detail` names it |
| `interrupted` | 4 | The runner received a stop signal; any failed container cleanup is reported as `cleanup_failed` instead |

`provider_error` and `model_mismatch` are judged before `timeout` and `cli_exit`. The quota and model wording is searched in stderr, in stdout lines that are not events, in every event except `system`/`init` and those that can quote the packet (`user`, `assistant`, `thinking`, and tool events), and in a result text that does not read as a review.

Only invalid output earns a rerun, once, with the same prompt. Both calls' tokens are counted. `tokens` is `null` when any call reported none, so a total never leaves a call out.

`findings.json` records the packet hash, prompt hash, slug, CLI version, expected and reported model, tokens, duration, timeout, and one entry per call with its raw stream path. For a completed review it adds the reviewer's `coverage`, the `verdict`, `counts`, and every finding with:

- `quote_found`: whether the quote is an exact substring of the named packet file. If not, the finding is dropped: `disposition` is `declined` with reason `quote_not_in_packet`.
- `repro_result`: `reproduced`, `not_reproduced`, `not_run`, or `null` when there is no `repro` or the finding was dropped. A `not_reproduced` finding becomes `advisory`.
- `fix_complexity`: `Routine` is raised to `Complex` when `specific_fix` is empty. `fix_complexity_reported` keeps the original.
- `disposition`: P2 and P3 are `advisory`. A surviving P0 or P1 is `pending` until triage and the fix round (P8) record `fixed` or `declined`.

Reproduction shows what the code does. Whether the stated expectation follows from the spec still needs triage.

## The `repro` sandbox

`--repro-command` is a JSON array: a command already bound to one candidate. It reads `{"schema": 1, "cases": [...]}` on stdin, where each case is in the oracle's case format plus an `id`, and prints `{"schema": 1, "results": {"<id>": "match" | "differ"}}`. `match` means the candidate produced exactly the stated exit status and output, so the claimed failure did not happen. Any other output, a missing case or a nonzero exit fails the review.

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
| Its `repro` fails on the faulty version and passes on the correct one. The scorer runs both itself | caught |
| It has no `repro`, and names the violated requirement and a line within three of the planted change | caught |
| Anything else, such as a `repro` that shows something different | open: a person decides |

| Outcome | Package | Meaning |
|---|---|---|
| `caught`, `missed` | faulty | A finding describes the planted defect, or none does |
| `needs_adjudication` | faulty | Nothing caught it, and a finding is open. The receipt lists the open findings without the model's name |
| `false_alarm`, `no_alarm` | clean | The verdict requests changes, or it does not |
| `failed_review` | both | The review gave no verdict, and no finding caught the defect. It is counted apart, never as `no_alarm` |

To decide open findings, write `{"schema": 1, "review_sha256": "<from the receipt>", "describes_the_defect": {"F1": true}}` with an answer for each, and score again to a new receipt with `--adjudication FILE`.

On a clean package, a finding with a `repro` that was not refuted is listed under `corpus_questions`. If it is right, the package is at fault and leaves the corpus for every arm.

**For the experiment runner.** `review` prints the `event` that [`experiment.py`](../pilot-telemetry/README.md#phase-2-experiments) records; add the `slot`. `corpus.py units` prints the unit metadata. Both work for a private corpus with the same layout outside this checkout. The ledger and the design don't fit in two places, and the scorer doesn't paper over them:

- **A clean packet whose review failed has no event.** The ledger takes only true or false for "changes requested", and false would call the failed review clean. This needs a decision before E2. Failures of the oracle, Docker or the runner are `infra` events, a provider or model error is a `stop`, and a failed review of a faulty packet is a miss.
- **A package found to be at fault can't be removed.** The ledger requires 24 faulty and 12 clean packets and can only exclude a pair for infrastructure or contamination.

## Tests

```sh
python3 -B -m unittest discover -s infra/tests -p 'test_reviewer*.py' -v
```

They use synthetic trees, the dev tasks and the dev corpus, a fake `docker` that plays the CLI (`infra/tests/reviewer/docker`), and the fake sandbox. They call no model and read no login, and start no container unless `REVIEW_CORPUS_DOCKER=1` adds the real sandbox.

## Not built or not verified

- **Live reviews of the corpus.** No model has reviewed it, so how hard the planted defects are is unknown.
- **Resource defects.** The `repro` format has no memory limit and no generated input, so a defect that only shows in memory can be caught by requirement and line, or by a person, but not by a `repro`.
- **Real CLI stream.** The runner expects a `system`/`init` event with `model`, and a final `result` event with `result`, `is_error` and `usage`. These names, the model name the CLI reports for a slug, and the wording of a real quota error are unverified. Check them on the first live call; an unexpected stream fails the review, it does not pass it.
- **Real Docker.** The `docker run` arguments have not been run against a daemon.
- **Profile.** The 300-second timeout is the runner's default and is recorded in each findings file, not yet in a profile.
- **Context packs.** Unchanged files come from the plan's `reads`. Packs with excerpts (P4) are not read.
- **Reported model.** `--reported-model` must match exactly, so a CLI update that renames the model fails every review until the operator updates it.
