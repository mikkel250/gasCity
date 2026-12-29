# Lane B design: native retries, one guard, one gate barrier

December 22, 2026. Frontier design consult. Applies to Gas City 1.5.1, the Option C container (uid 10001, `cap_drop: ALL`, `no-new-privileges`, `init: true`) and the C1–C6 Catalog batch. Read-only consult: nothing here had been built or run at consult time. Claims are marked **[source]** (read in the v1.5.1 tag), **[evidence]** (existing repo or lane B run) or **[assumed: P*n*]** (settled by probe *n* in [Probes](#probes)).

Revised the same day after an adversarial check against the v1.5.1 source and the Lane B evidence. See [What the check changed](#what-the-check-changed). The build order and the other work items are in [README.md](README.md).

## Decision

Keep Gas City's native check loop for retries and stopping. Put everything else in two root-owned programs that share one lock:

1. **`cursor-guard`** (rewrite of the existing provider wrapper): one single-threaded process that is a Linux child subreaper. It holds the seat lock, prepares a clean worktree, runs Cursor against a deadline, and does not release the seat until the kernel says it has no children left.
2. **`batch-stage gate`** (called by the check script): waits for the seat lock before judging, writes one verdict record, and **never returns a verdict it does not have**.

Four choices remove most of the outstanding lane B work:

| Choice | What it removes |
|---|---|
| Set native `max_attempts = 2`, not 3 | The same-contract stop. Two consecutive failures always end the bead, whether or not the identifiers match. No early-stop code. |
| A gate with an infrastructure problem holds and waits instead of exiting | Attempt accounting for exit 75. The control bead stays open, so no native attempt is spent. |
| Prepare the worktree at launch, under the seat lock | Reset logic in the gate, pre-created worktrees, `advance`, and separate handling of quality retry, crash relaunch and restart. |
| Drop the second "keeper" process | The guard/keeper race, rename ownership and pane fault tests. A lost guard fails closed on the `inflight` marker, and a container restart is the kernel-enforced cleanup. |

**Stop experimenting on the restart hold and the keeper.** The restart hold already passed: `c1-restart-evidence-5g7m_fpx` ended `verdict: held`, one launch, one claim, 76 s and two completed patrols after a real container restart, launcher exit 0 **[evidence]**. The December 22 handoff that lists it as not run predates that. The subreaper kill also passed, including detached, TERM-resistant and late-forked children (`guard-evidence-pu6nsqw3`, exit 0) **[evidence]**.

## What Gas City 1.5.1 does

| Fact | Basis |
|---|---|
| A compiled `[steps.check]` runs `processRalphControl` → `evaluateRalphIteration`. Any result other than pass, including exit 75, timeout and exec error, continues to the next attempt or exhausts. | [source] `internal/dispatch/control.go`; [evidence] `ff-7nb` |
| The formula spec (§3.1) says exit 75 is attempt-free. That is true only of the separate `processRalphCheck` handler, which our formula shape does not reach. Do not rely on the documentation here. | [source] `docs/reference/specs/formula-spec-v2.md`, `ralph.go` |
| The check loop has no hard-fail result. `max_attempts` is parsed before the check runs, so a check cannot stop the current loop early by editing metadata. `[steps.retry]` has a hard result but cannot be combined with `check`. | [source] `control.go`, formula spec §3.2 |
| On exhaustion the control closes as failed and the enclosing `abort_scope` is reconciled, so dependents never run. | [source] `processAttemptControl`; [evidence] `ff-ps5` never claimed |
| Before the check runs, GC copies only the worker's non-`gc.` metadata to the control bead. It writes no result until the check returns. If the dispatcher dies mid-check, the attempt stays closed, the control stays open, and the check runs again. | [source] order of writes in `evaluateRalphIteration` and `processAttemptControl`; runtime behavior [assumed: P2] |
| If the worker set `gc.outcome=fail`, the check script **is not run** and an attempt is spent. Both pilot prompts currently tell a blocked worker to do this. | [source] `runRalphCheck`; `city/agents/pilot-*/prompt.md` |
| The check gets `GC_BEAD_ID` (the attempt bead), `GC_ITERATION` and `GC_WORK_DIR`. `check.timeout` accepts any positive Go duration. | [source] `runRalphCheck`, `ConditionEnv`, `parsePositiveRalphTimeout` |
| All first attempts exist and are `open` from the moment the formula is cooked. Later ones are only blocked. In a six-bead batch each role therefore starts with six open attempt beads, not one. | [evidence] `c1-restart-evidence-5g7m_fpx/before-snapshot.json`: `ff-2el` (green, iteration 1) is open and blocked while red runs |
| A check that dies from a signal, or whose `gc.work_dir` is missing, counts as a failed check and **spends an attempt** if the dispatcher outlives it. The check timeout kills only the check's own process, not its children. | [source] `runOnceNoPreExecRetry` in `internal/convergence/condition.go`, `evaluateRalphIteration` |
| The check runs in the dispatcher's process group with a small, fixed environment. `HOME` is the city directory. | [source] `runOnceNoPreExecRetry`, `ConditionEnv.Environ` |
| Agents that restart too often are quarantined: by default 5 restarts in an hour. Quick refusals by the guard may count. | [source] `max_restarts`, `restart_window` in `docs/reference/config.md`; effect on refusals [assumed: P6] |
| GC can remove clean worktrees of closed beads. It is off by default and must stay off, because a closed attempt's worktree is waiting for its gate. | [source] `auto_reap_closed_bead_worktrees` in `docs/reference/config.md` |
| A drained session that doesn't acknowledge is killed after 5 minutes. A dispatcher blocked in a check can't acknowledge. | [source] `defaultDrainTimeout` in `cmd/gc/session_types.go`; effect on a blocked check [assumed: P2, P3] |
| Every attempt reuses the frozen step's `gc.work_dir`. | [source] `buildAttemptRecipe`; [evidence] `ff-adw` |
| Work held by a dead session is reopened, and a new worker can claim the **same** attempt. That costs no attempt, so `max_attempts` does not bound crash relaunches. | [source] `releaseOrphanedPoolAssignments`; [evidence] first tree-deadline run |
| Suspending the city empties desired state. It inhibits starts; it does not kill a pinned running session. | [source] `buildDesiredStateWithSessionBeadsAt`; [evidence] charter §2.4 |
| `max_session_age` skips sessions with claimed work. Stall timers measure progress, not elapsed time. There is no native worker deadline. | [source] `docs/reference/config.md`; [evidence] `ff-adw` |
| GC's session kill snapshots the pane's PPID tree and asks tmux to kill the session, which hangs up the pane. It then TERMs the remaining descendants, waits up to 2 s, KILLs them, and does the same to the pane leader. A subreaper keeps detached children inside that tree, so GC's own stop reaches them too. | [source] `internal/runtime/tmux/tmux.go` |
| `unshare(NEWUSER\|NEWPID)` returns `EPERM` in the container. | [evidence] `guard-evidence-*`, case `namespace` |

## Mechanism

### 1. Guard: one seat, one deadline, proven-empty exit

Same path and provider contract as today, rewritten in Python because Bash cannot call `prctl`. `python3` is already used by the installed profile validator. Per launch:

1. Install the signal handlers, then take the seat lock (`flock`), retrying for up to 2 s because a gate may hold it for an instant. The lock descriptor is not inherited by Cursor. Refuse if `hold` or `inflight` exists, and attempt a bounded `gc suspend` as today, so GC does not keep relaunching.
2. Under the lock, warm the city and `pilot` Beads stores with fixed `gc bd list` commands, a clean environment and discarded output. A failure or timeout (10 s total) refuses launch with 75, without a provider hold. Do this **before** enabling subreaping: a shared proxy started here belongs to PID 1. Then become a subreaper and create and fsync `inflight`, recording launch ID, start, budget and container incarnation (boot ID plus PID 1 start time).
3. For a role the batch uses, run `batch-stage prepare`. It answers *run*, *decline* or *fail*. *Decline* removes `inflight` and exits 0 without starting Cursor. *Fail* or a timeout becomes a `prepare_failed` hold. Preparation, including its descendants, has a separate 30-second limit to leave room in GC’s 60-second startup window. `status` uses this deadline during preparation and the worker deadline after launch.
4. Spawn Cursor directly with the same terminal, process group and arguments, and `PR_SET_PDEATHSIG=SIGKILL`.
5. Reap until Cursor has exited **and** `waitpid` reports `ECHILD`, or the monotonic deadline passes. Record Cursor's exit in `last-cli` and, while helpers remain, in `inflight`. Lingering children count against the deadline. Never exempt descendants by name.

   **Known residual:** if a shared Beads proxy dies after warm-up and a worker restarts it, the replacement is a descendant of the guard:
   - The guard kills it on stop or at the deadline.
   - If Cursor exits 0 while the replacement is alive, the guard waits until the deadline and latches `worker_wall_time_exceeded`. A successful run can therefore end in a hold that needs clear and resume.
   - The kill may interrupt other users of the shared store.
   - The next permitted launch warms the stores again.

   The frequency is unknown. Fix the proxy's idle lifetime outside the guard.
6. Normal end: 0/130/137/143 release; others hold. A CLI death by HUP within 250 ms of a guard HUP is a pane stop, not an isolated 129. The correlation wait after `ECHILD` does not count against the deadline.
7. HUP/TERM/INT: reap once before signaling, then stop the tree (TERM, 400 ms, repeated KILL) inside GC's 2 s grace. If cleanup is incomplete, hold `worker_stop_incomplete` and exit 143. Otherwise, a failure already observed before signaling still holds (CLI's code, or `prepare_failed` with 75). A stop with no prior failure releases and exits 143, even if a TERM handler exits nonzero.
8. Deadline: rename `inflight` to `hold` **before** killing, write the incident (`class: worker_wall_time_exceeded`, `provider: null`, `reaped_all: false`), stop the tree, set `reaped_all` to true only at `ECHILD`, then attempt a bounded `gc suspend`. Kill first and suspend second: the hold already denies launches, so a slow `gc` must not extend the overrun. If a gate's hold already exists the rename fails: keep `inflight`, record the incident inside it, and still kill the tree.

The budget comes from `worker_wall_time` in the root-owned profile, never from the environment. Missing, null or invalid means refuse. `composer-pilot-v1` has a null limit, so the new guard can't run under it: an image installs exactly one active profile, and the new one also covers the single-bead pilots. It starts at spawn, so it bounds claimed time from above.

`clear INCIDENT --reason` keeps its present behavior, including needing the seat lock, and gains one rule: for a guard incident without `reaped_all: true`, or an abandoned `inflight`, it succeeds only when the container incarnation differs from the recorded one. A new PID namespace proves the old processes are gone. Gate incidents have no worker tree and need only the seat lock. An abandoned `inflight` is cleared by its launch ID, which `status` prints. If both markers exist, `status` lists both and each is cleared by its own ID. That is also the documented recovery for abandoned reservations that §9 requires.

### 2. Prepare: a clean tree on every launch

`batch-stage prepare` runs under the seat lock, when no worker can be alive. It looks for this role's one attempt bead that a worker could take now: either ready, or `in_progress` because its session died. Gas City reopens such a bead, but it can start the replacement session a few seconds earlier, and a worker launched then finds no work and idles until its wall time (seen twice in the slice 2 rehearsal on December 25; the evidence was lost in a reboot). So prepare waits up to 15 s for the reopen, half of its 30-second limit. If the bead is still held it *declines* and records a `claim_held` refusal, which is not a launch and does not count toward `relaunch_limit`. The fourth such launch in a row for one attempt fails, and the guard holds with `prepare_failed`, so a claim that is never reopened still stops for a person. Use GC's own ready query rather than walking dependencies: every bead also has a `tracks` link to the open workflow root. An open bead is not enough, because all later beads are open too. More than one match is a failure.

- **None:** *decline*. If Cursor started anyway, it could claim an attempt that the gate creates a moment later, in a tree nobody prepared.
- **A single-bead pilot's bead** (those pilots use the same roles): *run*, with no worktree change. Prepare recognises one only by the work directory the single-bead formulas give that role, `/factory/pilot-runs/run-<id>/tests` for the test author and `.../implementation` for the implementer. A missing work directory, or any path that is neither that nor a batch stage, is a failure: it could be a batch bead with a damaged path, and launching it unprepared would skip the clean tree.
- **A batch bead:** do the steps below, then *run*:

- derives the accepted parent from the ledger: the previous bead's accepted green commit (or the frozen seed) for red, the same bead's accepted red commit for green. If the ledger is sound but has no such commit, Gas City may be skipping the rest of a failed batch: it closes the later steps one at a time, so each is ready for a moment. Prepare reads the attempt bead again for up to 10 s, and *declines* only once the bead is closed with `gc.outcome=skipped`. The 10 s limits when the last read may start, not when it ends; a slow read can use up the guard's 30 s, and the guard then holds. It logs that in `stage.log` and writes no ledger record. If the bead stays open, closes any other way or can't be read, prepare logs what it last saw and fails. A worker that forges `skipped` on a closed bead gains only a launch that doesn't happen;
- counts this attempt bead's launch records since the operator last cleared an incident for it. If there are already two, it fails with hold class `relaunch_limit`. Clearing that hold allows two more launches; without this rule the bead could never run again;
- if a worktree is already at that stage path, moves it with `git worktree move` to `attempts/<stage>-<n>/` with its branch, commits and dirty files intact, for diagnosis;
- removes a `factory.blocked` left on the attempt bead. The attempt is still launchable and no worker is alive, so the report came from a launch that died before it submitted, and the gate would otherwise charge it to the launch that follows. Prepare reads the bead back, and fails if the report is still there;
- creates a fresh worktree at the same path from the accepted parent, on a branch named for this launch;
- appends and fsyncs the launch record just before it answers *run*.

GC may kill the launch at any of these points, so each step must be safe to repeat. That includes finding no worktree, a leftover branch, or a stale Git lock file from a killed worker. A `git worktree add` that is itself killed leaves the stage path registered and locked, and Git's prune, move and add all respect that lock. Prepare removes the lock from the registration whose `gitdir` names this exact stage path, and from no other.

Workers can write the shared Git directory, so prepare and the gate run Git with hooks, `core.fsmonitor`, pagers, lazy fetches and every configured filter off and with `GIT_NO_REPLACE_OBJECTS=1`. `pilot-run` runs its own Git the same way. A worker of another run may be alive then and add a filter after the config was listed, so `pilot-run prepare` uses no Git command that runs filters or reads attributes: it writes the files from their blobs itself. A planted command or replace ref therefore neither runs nor changes which files the accepted parent checks out. A Git config that includes another file is refused, because its commands can't be listed (`infra:git`). Prepare also compares every file's bytes with the accepted parent's.

It never touches a stage whose attempt bead is closed, so it cannot destroy a commit waiting for its gate.

### 3. Gate: barrier, one verdict, or wait

`check-red` and `check-green` `exec` `batch-stage gate`, so no shell sits between the dispatcher and the gate.

**The gate must not die before the dispatcher.** GC stops a session by signaling the dispatcher and the gate together. If the gate dies first, the dispatcher sees a failed check and spends an attempt, or exhausts the bead. The gate therefore catches HUP, TERM and INT, stops its own child processes, writes no verdict, and stays alive until its parent process has changed. Then it exits. It looks for a stop and for a lost parent while it waits, once more after the judge exits, under the ledger lock right before it appends the verdict, and right before it returns any status, a replayed one included. A stop seen after the append takes the same path: the gate outlives the dispatcher and the rerun replays the record. One window cannot be closed: a stop that lands after that last look and before the process is gone goes unseen. The gate then exits with the status of the verdict it has already recorded, which is what the rerun would replay. It also exits whenever it finds the parent gone, so an orphan cannot keep the gate lock. Detect this by polling `getppid`. Do not use `PR_SET_PDEATHSIG` here: it fires when the Go *thread* that started the gate ends, which can happen in a healthy dispatcher.

In order:

1. Take a gate lock for each try, so a check restarted by GC cannot overlap its predecessor. With the lock held, look for a `gate_infrastructure` hold again: another gate may have published one while this one slept or waited. If there is one, free the lock and poll, without using up a try. An unreadable hold (see the rule below) may be a gate's, so it counts as one: the gate polls until it can be read as a guard's hold or is gone. The wait for the lock is bounded by what one try of another gate can take (the limits on the seat, the judge and the commands it runs, plus the deadline of a worker that is still running). Past that, the try fails with `infra:lock`. A reservation's deadline counts only if the guard could have set it: no further away than the guard's limit on prepare or `worker_wall_time`, read from the profile under the guard's own conditions (no symlink, a regular file, owned by root, writable by nobody else, within Go's duration range) and otherwise taken as the 30 s of prepare. Without such a deadline the gate waits as if there were no reservation, here and at the barrier, and ends in the hold.
2. Read the manifest and the ledger. If this attempt bead already has a verdict in the ledger, replay it. This covers a crash between our write and GC's. Drop an incomplete last line first; it was never returned. A complete record may be a killed writer's and still only in memory, so every read syncs the ledger before anyone replays a verdict or builds on one. The whole ledger is then checked by the two rules below, here and in prepare. The gate also requires the attempt's launch to be for its own bead, stage, iteration and lineage parent. Anything else is `infra:ledger`, never exit 0 or 1. Because the manifest is read first, a damaged manifest now stops a replay as an infrastructure fault too; that is intended, since a recorded verdict is an answer only for the manifest it belongs to.
   **The rule for markers:** `inflight` and `hold` are each absent, exactly what their writer produces, or unreadable, and unreadable always takes the safe path: it blocks like a gate's hold, fails the barrier and gives no deadline. One function decides, from a list of what is allowed: a UUID, then either class `gate_infrastructure` (only as `hold`) or a class that `cursor-guard` writes with its container incarnation, a true or false `reaped_all` and a finite, positive deadline. Nothing else inspects raw values. `reservation` is an allowed class of a hold, because the guard renames before it records why. A new guard class must be added to `GUARD_CLASSES` in `batch-stage`, or its holds stall the gate until they are cleared; a test compares the list with the guard's source.
3. **Barrier:** acquire the seat lock, inspect the markers, release it. The barrier passes if there is no `inflight` and no guard hold with `reaped_all` false, or if the container incarnation differs from the one those markers record. The free lock alone proves nothing: a guard that was killed, or that gave up on an unkillable process, also releases it. With the marker check, this proves the worker and its descendants are gone. It closes three holes at once: writes after submission, a lingering session claiming the next attempt with its old conversation, and a retry overlapping its predecessor. The wait lasts until the reservation's own deadline plus the kill margin; past that, or if the lock is free but a marker still fails the test above, it is an infrastructure failure. A wall-time hold with `reaped_all: true` that lands after submission does not block judging the submitted commit; it only blocks new launches.
4. Resolve the commit once and judge a clean export of that SHA. The gate reads `HEAD` only after the barrier has proved the worker tree gone, records that SHA before judging, and judges and accepts the same SHA on every rerun, so a commit that a lingering process adds later is never accepted without being judged.
5. Append one fsynced record to `ledger.jsonl`: run, profile, `config_sha256`, stage, attempt bead, iteration, parent, commit, class, check identifier, reason, digest. The ledger with the new record must pass the same check first, so the gate never writes or returns a verdict that the next read would refuse. If the write or its sync fails, the gate truncates the record away and syncs again before it retries, so a retry never finds a record that may exist only in memory. Linux reports a failed sync once and a later sync can then succeed without the data, so a process that could not take a record back, or whose sync before a read failed, never reads that ledger again. It holds, and only a new gate process (a native stop and start of the city) reads the ledger afresh.
6. Exit 0 for pass, 1 for a quality failure.

**Ledger rules.** One function, `check_ledger`, applies both to every record on every read, and to the ledger plus the new record before every append. `pilot-batch` reads for `pilot-run` through the same code: it loads the `batch-stage` installed beside it as a module, so there is no second copy of the rules, and `config_sha256` covers both files. It takes the ledger lock, so it never sees a record half written by a live writer, and leaves out an unfinished last line without cutting it off. It does not sync the ledger: Linux reports a failed sync once, and the gate must be the one to see it.

- **Integrity.** Each record carries a SHA-256 digest over the digest before it and its own content; the first continues from a digest of the run, profile, configuration and plan. A changed, repeated, moved or missing record breaks the chain, unless only the last records are missing. This detects damage. It is no defense against someone who recomputes the chain: the digests have no key, and workers share the gate's uid, so a worker can rewrite the whole ledger into one that follows both rules. `pilot-run wait` would believe it. `pilot-run verify` does not rely on it, because it runs `judge.py` again on every accepted commit.
- **Order.** Every record has the run's identity, and all records of an attempt agree on bead, stage, iteration and parent. An attempt has its launches and refused launches first, with at least one launch, then at most one judging record, then at most one verdict, then nothing. A judging record names a full commit SHA and an integer seed. A judged verdict repeats the commit and seed of its judging record. A bead and stage have at most one pass.

A pass has the check `<stage>:pass`. A quality failure has another check of its own stage that `judge.py` uses for quality failures, or it is `worker:blocked`, `worker:self-failed` or `gate:missing-verdict`, which have no commit. The same function applies this to the judge's answer (`infra:judge-output` if it does not fit) and to the ledger, and a test compares it with the names in `judge.py`.

**Missing last records** cannot be detected, and accept nothing. Without its verdict, an attempt whose check Gas City runs again is judged again, on the recorded commit and seed if the judging record is still there. Without its launch, the gate has nothing to judge and holds. Prepare starts the next stage only from a recorded pass, so if that is gone it fails and the guard holds. Two things are lost:

- **The reason for a retry.** If a quality verdict goes missing after Gas City has created attempt 2, attempt 1 is not judged again. Prepare records `gate:missing-verdict` for it, so the name of the original failure and its feedback are gone, and attempt 2 starts without them. If the launch record of attempt 1 is gone too, prepare fails and the guard holds.
- **The relaunch count.** Each missing launch record allows one more relaunch of that attempt, so losing several allows several.

**Infrastructure failures** (barrier timeout, unreadable Git objects, missing toolchain, corrupt manifest, outer process timeout, ledger write failure) retry inside the same invocation: three tries, 5 s and 20 s apart (the barrier is waited on once). If they persist, the gate writes a hold with class `gate_infrastructure` by building it in a temporary directory and renaming it into place. It does so before it frees the gate lock, so no other gate can start a try in between. Only a gate that could not get that lock, or whose error escaped the three tries, publishes without it; a try that is already running then finishes. If a hold already exists, that one stands and the gate logs its reason in the ledger directory. The gate then attempts `gc suspend` and polls until no hold remains; a suspend call that cannot even start changes nothing, because the hold stands. Faults outside the judging get the same treatment: a gate lock that cannot be opened or stays taken, a FIFO, a symlink or anything else but a regular file in place of a lock, the ledger, the manifest or the plan (refused, never waited on or followed), and a check directory that has vanished (`infra:context`) count as tries, and an error that escapes the three tries altogether is logged and retried, with a hold on the third in a row. A gate that starts and finds a `gate_infrastructure` hold goes straight to polling. Then it judges the same commit. Suspension will probably stop the dispatcher after its 5-minute drain limit, and GC reruns the check after resume (P2). A rerun repeats the barrier and the judging, so judging itself must stay well under 5 minutes. In every case no attempt is spent and the worker's commit is not wasted. Set `check.timeout = "168h"`: that value is only a backstop, and all real timeouts live inside the gate.

If the source of a failure is ambiguous, it is infrastructure. The gate never guesses a pass or charges a guess.

**Check identifiers** are stable strings such as `red:scope`, `red:test-passes-early`, `green:test-modified` and `green:test:TestListQuiet` (first failing test by name; the record lists the rest). They are recorded for the planner and for measuring whether a third attempt would ever pay.

**Blocked workers:** change both prompts so a worker never sets `gc.outcome=fail`. It sets non-`gc.` metadata `factory.blocked=<reason>` along with the usual `gc.outcome=pass`, which here means only "submitted", and closes. The gate reads `factory.blocked` first and records `worker:blocked`. It must read it from `GC_BEAD_ID`, the attempt bead. GC also copies it to the control bead, where it would still be set during attempt 2. If a worker disobeys, native accounting still spends the attempt and the next launch is still clean; the next gate records the gap as `worker:self-failed`.

### 4. Attempt budget and lineage

`max_attempts = 2` per step, from the profile. The ledger is evidence, not a second counter, so it cannot disagree with GC about when to stop. `pilot-run prepare` refuses a plan digest that any earlier run launched, whatever became of that run, unless given `--trial REASON`, recorded in the manifest. `launch` checks again under its lock. The answer comes from the launch records alone: counting spent attempts from the ledger let a shortened or damaged ledger give a free repeat. `report` shows how attempts were spent. A changed plan is the planner redesign that §9 asks for; an A/A rerun is an explicit new trial. Workers cannot call either path to earn attempts.

The gate decides *when* to judge and *what to do* with the result. The rules for a good red or green commit live in one separate module (W2 in [README.md](README.md)), which the gate calls. When `prepare` starts attempt 2, it adds the failed check identifier and at most 4 KiB of gate output to the worker's pack, never the earlier diff.

## Requirements I would change

| Requirement | Recommendation |
|---|---|
| Up to 3 attempts, plus stop after two consecutive failures with the same identifier | **Use 2.** The charter calls 3 a target and the stop a proposal. A third attempt helps only when failures 1 and 2 differ. Read that from the ledger after the first live batch, then decide. Supporting it now needs a Gas City change or a second stop mechanism. |
| Survive loss of the guard itself | **Fail closed, do not self-heal.** Same-uid workers can kill any in-container watchdog, and the trust model is accident-resistant. `inflight` denies new work; restart kills the rest. |
| Continue automatically after an overrun | **Hold for now.** An overrun may be a stalled provider, and mid-session quota behavior is unverified. The guard has the worker's own session identity, so it could later close the attempt as a counted failure. Consider that once a live overrun has been diagnosed. |
| Never charge an infrastructure failure | Met for gate failures. A worker crash gets one free relaunch of the same attempt, then a hold. One gap remains: GC never runs the check if the stage's worktree is missing, and charges the attempt. Only a worker deleting its own worktree should cause that. |

## Rejected alternatives

| Alternative | Why not |
|---|---|
| `timeout` or a process-group kill | Misses `setsid` children. |
| PID namespace per worker | `EPERM` without adding capabilities or relaxing seccomp. That weakens isolation to gain what the subreaper already gives. |
| cgroup kill / `GC_AGENT_SLICE` | The slice needs a systemd user manager; the container has none and no delegated cgroup [assumed; not needed]. |
| Container per worker | Strongest containment, but needs a Docker socket or a host orchestrator. Phase 4 scope in the charter. |
| Guard plus keeper | Same uid and shared code, two owners of one marker, and both can still be killed. Adds races without changing the trust boundary. |
| `gc session suspend` as the deadline | One run left all three tracked processes alive at 57 s (`ff-77k`) and the session active again [evidence]. Fine as an operator control, not as enforcement. |
| Rely on exit 75 | Spends an attempt on this path [source, evidence]. |
| `max_attempts = 1` and re-cook from a script | Moves retry, dependency and resume state out of GC. The native loop already does it. |
| Force-close the attempt or control bead | An ordinary close is refused for a non-assignee; a forced close produced no checker artifact and inconsistent settlement [evidence]. |
| Gate-side ledger that enforces a cap of 3 | The gate cannot stop the native loop early, so it would need the hold as a stop and would leave a workflow that never settles. |
| Patch or fork Gas City | A small upstream fix to `evaluateRalphIteration` would be worth proposing, but nothing here should wait for it. |

## Failure modes

In this table, "resume" means `gc resume`, then `gc reload`. Without the reload, Gas City can take up to about six minutes to claim ready work.

| Event | Result | Attempt spent | Needs operator |
|---|---|---|---|
| Quality failure, attempt 1 | Ledger record; GC issues attempt 2; launch gets a fresh tree | Yes | No |
| Quality failure, attempt 2 | GC exhausts; scope aborts; dependents never run; worktree retained | Yes | Planner redesign |
| Gate cannot reach a verdict, recovers within three tries | Logged; same commit judged | No | No |
| Gate infrastructure failure persists | Hold; same commit judged after clear | No | Clear, resume |
| Worker exceeds its wall time, including detached or late children | Hold, tree killed, `ECHILD` recorded | No | Clear, resume |
| Kill cannot empty the tree (uninterruptible task) | Hold with `reaped_all: false` | No | Restart container, then clear |
| Worker exits but leaves a background child | Guard keeps the seat until the child exits or the deadline kills it | No | Only at deadline |
| GC or operator stops the session before a failure | Guard empties the tree and exits 143; same attempt relaunches clean | No; third launch holds | Only after the third: clear, resume |
| GC stops the dispatcher while a gate runs | Gate outlives the dispatcher, writes no verdict; check rerun | No | No |
| Guard is SIGKILLed during its own kill | Hold with `reaped_all: false`; barrier refuses to judge | No | Restart container, then clear |
| Launch finds no ready bead | Declined; Cursor never starts | No | No |
| Launch finds a step that Gas City is about to skip after a failed one | Prepare waits up to 10 s for the skip, then declines; Cursor never starts and the batch ends as failed | No | No |
| Launch finds its bead still claimed by a dead session | Prepare waits up to 15 s for the reopen, then declines; Cursor never starts | No | Only after the fourth in a row: clear, resume |
| Guard is SIGKILLed | Cursor gets SIGKILL; `inflight` denies launches; gate barrier turns into a hold | No | Restart container, then clear |
| Guard is frozen | Seat stays locked and no new work starts, but the worker is **not** bounded | No | `status` reports it overdue; restart |
| Container restarts while a worker runs | `inflight` persists and denies launches; a commit submitted before the restart is still judged | No | Clear (new incarnation is accepted), resume |
| Container restarts under a hold | Hold and suspension persist | No | Clear, resume |
| Container restarts during a gate | GC reruns the check; ledger replays or judges | No | No |
| Provider or CLI error exit | Existing hold, no retry or fallback | No | Clear, resume |
| Worker submits and never drains | Barrier waits; idle sleep or the deadline ends it; the commit is still judged | No extra | Only at deadline |
| Worker sets `gc.outcome=fail` | Check skipped by GC; next launch still clean | Yes | No |
| Stale worker edits the tree after submitting | Impossible once the barrier passes; the gate judges a fixed SHA | – | No |
| Disk full | `inflight`, launch or ledger write fails closed before Cursor starts or a verdict returns | No | Yes |

One residual gap is accepted: a frozen guard. The host-side `pilot-run wait` already runs outside the container, so slice 3 has it report an overdue `inflight`, and the operator restarts the container.

## Probes

Each settles one assumption offline in a disposable, network-none container. Slice 0 runs them together.

| ID | Assumption | Pass condition | If it fails |
|---|---|---|---|
| P1 | A drained worker's session ends while the dispatcher is blocked in the check's barrier | Seat lock frees while the check is still waiting; no second claim by the old session | Release the seat from the guard once its claimed bead closes, by stopping the tree |
| P2 | A check stopped by city suspension, a native stop of the dispatcher session, or container restart is rerun with no attempt spent, given the gate's signal rule | For each of the three: same attempt bead, `GC_ITERATION` unchanged, no `gc.attempt_log` entry, budget intact after resume. Run a control with a check that dies on HUP and record what it costs | The gate stops calling `gc suspend`. The hold alone blocks launches, and the runbook tells the operator not to suspend while `status` shows a gate running |
| P3 | A check can block for over 10 minutes without GC spending the attempt. Recycling the dispatcher is acceptable if P2 holds | One control bead, no new attempt, then a normal pass. Report how often the dispatcher was recycled | If recycling never lets a check finish, cap each wait below the drain limit and return to the supervisor for a redesign |
| P4 | `gc bd list` and `git worktree add` before Cursor starts stay inside GC's 60 s startup window | Session reaches `active`; one launch | Raise `[session] startup_timeout` |
| P5 | The guard finishes on GC's stop before its leader KILL, with a TERM-resistant detached child | No `inflight` left and no survivors after `gc session suspend` | Shorten the TERM window |
| P6 | A declined launch (guard exits 0 without starting Cursor) or a refused one (hold present) neither loops nor blocks later work | At most a few relaunches and no quarantine; when a bead becomes ready, or the hold is cleared and the city resumed, one normal launch claims it | Hold the seat and poll for a ready bead under the launch budget instead of exiting. Not needed: recovery [works](../../evidence/2026-12-27-guard-refusal-recovery.md) when the operator runs `gc reload` after `gc resume` |

## Offline qualification

All use fake Cursor, no factory volumes, credentials or network. Each negative case must fail for its named reason.

**Guard**
1. Deadline kills a tree with a double-forked `setsid` child, TERM-resistant leaves and a child forked during TERM; `reaped_all` is true and every recorded PID is gone.
2. The CLI exits early but leaves a detached child: the seat stays held, then the deadline applies.
3. Hold is written before the first kill, and survives a failing or hung `gc suspend`.
4. Missing, zero, negative or malformed budget: no launch.
5. Exit codes 0/130/137/143 release; 1 and 129 hold. A shared pane HUP releases with 143; a literal exit 129 does not. `--help`, `--version` and `status` never reserve.
6. Guard SIGKILL: Cursor dies, the next launch is refused, `clear` is refused in the same container and accepted after restart.
7. Terminal, resize, input and arguments are unchanged through the real tmux session, fresh launch only (the baseline uses `wake_mode = "fresh"`).
8. Native session stop (P5).

**Batch**
9. Quality failure then pass: two different worker processes, second tree starts at the accepted parent with no residue, first tree retained, dependent runs.
10. Two failures with the same identifier, and two with different ones: both stop at two; no third launch; dependents never claimed.
11. Transient gate fault recovers in place: one attempt, one worker launch.
12. Persistent gate fault: hold, no attempt spent; after clear and resume, the original commit passes with no new worker.
13. Restart during a gate, during a worker, and under a hold: matches the failure table.
14. Overrun on C1 red: hold; one launch; no new claim for 75 s and two patrols, before and after restart; clear and resume gives the same attempt a clean tree.
15. Crash relaunch: second launch clean, third refused as `relaunch_limit`; after clear and resume, the same attempt launches again.
16. A worker that lingers after closing, then writes to the tree and tries to claim again: the gate waits, the late write has no effect, and attempt 2 goes to a new process.
17. `factory.blocked` and a disobedient `gc.outcome=fail`: two attempts at most, clean trees.
18. Prepare with all twelve attempt beads open picks the one unblocked bead for the role. With none ready, it declines and Cursor never starts. Kill `prepare` after each of its steps; the next launch still gets a clean tree.
19. Native stop of the dispatcher session during the barrier, during judging and during a hold poll: no attempt spent, no orphan gate, one ledger verdict.
20. Guard SIGKILLed between writing the hold and emptying the tree, with a survivor: the barrier refuses to judge until a restart.
21. A gate hold and a guard deadline at the same moment: one hold, the tree is killed, and neither marker is lost.
22. Full C1–C6 with one injected quality failure and one injected infrastructure failure: 12 accepted stages, 13 worker launches.

**Canaries:** a known-good control, and an empty diff, missing manifest, missing ledger, no tests found and out-of-scope file, each with its expected identifier.

## Implementation slices

Run in order. Slice 0 can overlap slice 1. Slice 2 also needs W2, and slice 3 needs W1 and W2 (see [README.md](README.md)). Slices 1–3 change gate contracts or `cursor-guard`, so each is an owner-merge PR with `--full` review. Use a new clean worktree from current `origin/main` for each slice. The existing `gasCity-lane-b` worktree is a read-only source of probes and evidence: don't clean it, and don't commit its evidence directories.

### Slice 0: settle P1–P6

```text
Outcome: One offline probe script that answers P1–P6 in
docs/plans/frontier/lane-b-design.md for Gas City 1.5.1, and a short evidence
note stating pass or fail for each with run IDs.

Acceptance:
- Each probe asserts the pass condition in the design's Probes table against
  bead state, process identity and launch counts, not elapsed time alone.
- A failed or inconclusive probe is reported as such. Do not redesign.
- P2's stand-in gate follows the signal rule in the design's Gate section, and its
  control does not.
- The container is removed on every exit path, including interruption.

Scope: new files under infra/tests/catalog-batch/ and docs/evidence/. Reuse the
existing rehearsal image, runner and fake workers. Probe-only stand-ins for the
guard and gate are fine.

Hard stops: never touch project gascity-factory-clean-v1 or any factory volume.
No network, credentials, real Cursor calls or added container capabilities. No
changes to city/, profiles/ or installed gate scripts. Do not commit or push.

Evidence: internal/dispatch/control.go and ralph.go in gascity v1.5.1;
docs/evidence/2026-12-21-catalog-seed-and-worker-cap.md; the untracked lane B
probes tree-overrun, tree-restart and guard-deadline/ in
/Users/mikkel250/coding/gasCity-lane-b/infra/tests/catalog-batch/ (read only).

Done: the probe runs clean and the note is written, or you return a concrete
blocker.
```

### Slice 1: the guard

```text
Outcome: cursor-guard enforces a hard wall-time limit on a worker and all its
descendants, keeps today's latch behavior, and frees the seat only when no
descendant remains.

Acceptance:
- Behaves as "Guard: one seat, one deadline, proven-empty exit" in
  docs/plans/frontier/lane-b-design.md, including the clear rule for unproven
  containment and abandoned reservations.
- Qualification tests 1–8 pass, each negative case for its stated reason.
- Existing cursor-guard unit and rehearsal suites pass, updated only where the
  design changes behavior; list every changed assertion and why.
- One process, one file, Python standard library only, run with python3 -I.
- `status` reports an overdue reservation, and every marker with the ID that clears it.
- Tests 20 and 21 pass for the guard's side, using a stand-in gate.

Scope: infra/experimental/cursor-guard, infra/worker-guard.sha256, its tests, and
a new test directory if needed. Leave a clear call point for `batch-stage
prepare` with its run, decline and fail answers; test it with a stand-in and do not
implement it. The budget is read from the root-owned profile; use
a test fixture profile here and do not edit profiles/.

Hard stops: no second watchdog process. No added capabilities, seccomp changes or
privileged containers. Never touch the live factory or its volumes, and make no
real Cursor calls. Do not log prompts, CLI output or credentials. Do not install
or publish anything. Do not commit or push.

Evidence: guard-deadline/guard.py in
/Users/mikkel250/coding/gasCity-lane-b/infra/tests/catalog-batch/ has a working subreaper
stop loop that passed in guard-evidence-pu6nsqw3. Its keeper, race and
rename-ownership code is not wanted. unshare returns EPERM in this container.
GC's session kill allows 2 s between TERM and KILL. The last pane run
(guard-evidence-vq_9h7ln) failed after a keeper kill, with no reason saved in its
evidence directory; that fault no longer exists in this design.

Done: scoped change finished, local checks run, failures you caused fixed and
rerun, result or concrete blocker returned.
```

### Slice 2: prepare and gate

```text
Outcome: a root-owned batch-stage program gives every worker launch a clean
worktree from the accepted parent, and gives Gas City exactly one trustworthy
verdict per attempt, without spending attempts on infrastructure failures.

Acceptance:
- Behaves as "Prepare", "Gate" and "Attempt budget and lineage" in
  docs/plans/frontier/lane-b-design.md.
- Qualification tests 9–22 and the listed canaries pass in the native fake-Cursor
  rehearsal with max_attempts = 2, using the real guard from slice 1.
- Existing catalog-batch modes still pass.
- Every verdict comes from the W2 judging module (docs/plans/frontier/README.md).
  Don't build a second set of red or green rules.
- The gate follows the signal rule: it never exits before the dispatcher on HUP, TERM
  or INT, and never outlives it.
- When prepare starts attempt 2, the worker's pack includes the failed check
  identifier and at most 4 KiB of gate output, never the earlier diff.
- Ledger records also carry plan_sha256, bead, start time and end time.
- A gate that inspected nothing never passes. Ambiguous failures are
  infrastructure, not quality.
- Killing the gate at any point and rerunning it gives the same verdict and no
  duplicate ledger record.

Scope: new infra/pilot-workflow/batch-stage, its tests, the prepare call in
cursor-guard, and infra/tests/catalog-batch/. The rehearsal may use its own copy
of the check assets.

Hard stops: Gas City owns attempts, dependencies and scheduling; the ledger
records and never counts toward a stop. Do not close, reassign or force beads from
the guard or gate. Do not change live formulas, prompts or profiles. Reference
solutions and fault fixtures under infra/tests/ must not be copied into anything a
worker can read. Never touch the live factory, and make no real Cursor calls. Do
not commit or push.

Evidence: slice 0's note on P1–P6; the "What Gas City 1.5.1 does" table; in
particular, any nonzero check exit spends an attempt, and GC skips the check when
the worker set gc.outcome=fail. infra/pilot-workflow/check has the existing red and
green rules to keep.

Done: scoped change finished, local checks run, failures you caused fixed and
rerun, result or concrete blocker returned.
```

### Slice 3: live wiring

```text
Outcome: a factory image and configuration that can run C1–C6 natively under the
new guard and gate, installable by the operator and proven offline from that image.

Acceptance:
- A catalog-batch formula runs the six beads serially, red then green, with
  max_attempts = 2, abort_scope and the 168h check backstop. Scope and context come
  from the planner's packs.
- A new versioned profile sets max_attempts_per_step 2, worker_wall_time "30m"
  and the gate timeouts. The validator accepts it and rejects a mismatch in each. It
  also rejects auto_reap_closed_bead_worktrees.
- The new profile is the image's only active one, and the guard, validator and
  pilot-run all read that one. It covers the single-bead formulas too, with their
  existing single attempt and 2m check timeout stated per formula. The
  composer-pilot-v1 file stays unchanged as a record; its null wall time means the new
  guard refuses it.
- One protected formula per bead count from 5 to 8, generated by a checked-in script.
  Bead IDs and the plan hash are variables. A plan never adds or edits a formula at run
  time.
- pilot-run prepare takes an accepted schema 2 plan (W1), reruns preflight, stores the
  plan read-only with its SHA-256, and uses base
  2aff2b21b6a5fb9d9b192013db169ab83738b9b6.
- config_sha256 covers batch-stage, the judging module and all its files (including
  flat-test.go if still used), the formulas and the new profile. Plans vary per run, so
  their hash is recorded separately.
- The launch snapshot binds base, plan hash, bead order and the manifest's own hash,
  and completion compares them (gate-audit.md F10). pilot-run prints them at launch so
  the operator can keep a copy outside the container.
- The profile records the planner as a one-shot composer-2.5 role with a timeout.
- A verify command reruns the judging rules on every accepted commit, writes its results
  apart from the originals, checks main and config_sha256, and prints the approved chain
  (ordered commits with bead and stage, plan hash, base, profile and config hash).
- The single-bead pilots still work.
- pilot-run can prepare, launch, wait on, and report a batch; it refuses an
  launched plan without --trial REASON; wait reports an overdue reservation.
- Prompts use factory.blocked and never gc.outcome=fail. Worker instructions take
  their task from the pack and suit any Catalog bead.
- The full C1–C6 rehearsal (test 22) passes from the built image, and the runbook
  covers clear, resume, restart recovery and rollback, and includes the "Escalation
  policy text" from docs/plans/frontier/roadmap-phase-1b.md.

Scope: city/formulas/, city/agents/pilot-*/prompt.md, city/assets/pilot/,
profiles/ (new file), infra/pilot-workflow/pilot-run, infra/pilot-profile/, the
image build files, their tests, PILOT_RUNBOOK.md.

Hard stops: do not install on, restart or dispatch to gascity-factory-clean-v1.
Keep composer-2.5, one seat and the existing billing route. No publishing
credentials, held-out oracle content or reference solutions in the image. No
changes to Compose isolation or infra/tests/compose-rendered.json. Do not commit or
push.

Evidence: docs/plans/phase-1b-catalog-batch.md, docs/plans/frontier/roadmap-phase-1b.md
("Shared contracts" and gaps 4 to 8), infra/planner/catalog-batch.json,
infra/pilot-profile/validate-profile.py (its POLICY constants pin the v1 shape),
infra/option-c/verification.sh, the slice 1 and 2 results.

Done: scoped change finished, local checks run, failures you caused fixed and
rerun, result or concrete blocker returned.
```

## For the owner at merge

- **Two attempts per step instead of the charter's target of three.** Merging slice 3 accepts it. Charter §4.3 and §9 should then be updated to match.
- **A 30-minute worker limit.** This is a starting value taken from the existing `pilot-run wait` default, not from measured worker durations. Revisit it after the first live batch.
- **An overrun pauses the factory until someone acknowledges it.**

After slice 3 merges, installation is W9 and the live batch is W10 in the roadmap.

## Residual risks

- A SIGKILL that hits only the gate after it has recorded a **pass** leaves Gas City and the ledger in disagreement: Gas City spends the attempt and creates attempt 2, while the ledger says attempt 1 passed. Every launch of attempt 2 then fails in prepare with `infra:ledger` ("no single failed verdict for iteration 1") and the guard holds `prepare_failed`; clearing and resuming repeats it. This fails closed and loses nothing: no worker starts, the pass and its commit stay in the ledger, and the tree is retained under `attempts/`. There is no recovery in this slice. The operator can leave the run held for diagnosis, or end it and start a new trial of the plan (§4).
- A stop that lands between the gate's last look and its exit is not seen (see the gate's signal rule). The status returned is that of the recorded verdict.
- After a failed ledger sync, the process that saw it stops reading the ledger, but a later process syncs again and believes a success. Closing that would mean rewriting the ledger after any storage error, which this slice does not do.
- A frozen guard leaves its worker unbounded until someone restarts the container.
- Workers share the guard's uid and could tamper with its state or the shared Git directory. The charter accepts this until Phase 4.
- How the real Cursor CLI behaves on a mid-session quota failure is still unknown. If it hangs, the deadline holds the factory; if it retries internally, usage is bounded by the deadline.
- The [Slice 0 evidence](../../evidence/2026-12-23-lane-b-slice-0.md) records P1–P5 and P6 decline passing; P6 refusal recovery remains unqualified. Slice 1 must qualify that guard path or adopt the documented fallback before owner merge, and slice 2 still needs an end-to-end check. If P1 or P2 fails in later verification, hold slice 2 until the design fallback is chosen.
- A SIGKILL that hits only the gate, such as an out-of-memory kill, still spends an attempt.

## What the check changed

The first version of this design had these defects. The text above already contains the fixes.

| Defect | Basis | Consequence if built |
|---|---|---|
| `prepare` looked for "the single open attempt bead", but all attempts are open from the start | [evidence] `before-snapshot.json` | Ambiguous match on the first launch of any batch; wrong tree or an immediate hold |
| A gate killed just before the dispatcher counts as a failed check | [source] `condition.go`, `control.go`, `tmux.go` | `gc suspend`, which the gate, the guard and `clear` all call, could spend an attempt or exhaust a bead |
| The barrier trusted the free seat lock when a hold had `reaped_all: false` | Design logic | Judging, and possibly a retry, beside a live worker |
| `relaunch_limit` stayed in force after the operator cleared it | Design logic | The bead could never run again |
| A launch with no ready bead started Cursor anyway | Design logic | An idle session could claim attempt 2 in the old tree, and used quota |
| Guard and gate could both create `hold` | Design logic | Failed rename at the deadline, or a lost incident |
| The guard refuses a missing limit, but the only profile has a null one, and slice 3 kept it valid | [evidence] `profiles/composer-pilot-v1.json` | The single-bead pilots, including W9's live check, could not launch |
| An orphaned gate could keep the gate lock while polling | [source] the check timeout kills one process only | The rerun check blocks behind it |
