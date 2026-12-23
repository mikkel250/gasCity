# Offline worker deadline

From the checkout, run `python3 -B infra/tests/catalog-batch/guard-deadline/test_ownership.py` for deterministic rename and failure checks, then `infra/tests/catalog-batch/guard-deadline/run` for the Linux process tests. The latter needs the local `gascity-pilot-rehearsal-city:latest` image. It creates one private, network-none city, drops all capabilities, uses `no-new-privileges` and default seccomp, mounts only read-only fixtures, and uses no volumes. `guard-evidence-*/` beside this directory contains the before/after JSON lines and a cleanup receipt. A successful run must exit zero; `removed` alone is not a pass.

Each case has separate state in the container's writable layer. The guard launches only `fake-worker` directly, with no workflow, provider or dispatch. Its two-second monotonic budget starts immediately before spawn, not at a claim. On overrun it renames `inflight` to `hold`, writes a non-provider incident, attempts a bounded `gc suspend`, and then terminates descendants even on failure. The tests allow six seconds after deadline, including suspension (three-second timeout) and stop (two seconds including a 400 ms TERM window). These are fixture values, not proposed production settings.

## Independent clocks

For the fault cases, `guard.py --keeper` starts the guard as its only child, without changing its process group. The keeper starts a separate monotonic timer **before** spawning the guard: a margin of six seconds: the three-second suspend limit, the two-second stop limit, and one second to spare. It polls the guard's exit status and does not read the guard's deadline or incident to decide when to act. It tries the same atomic rename, skips suspension, kills a hung guard to adopt its workers, and stops its tree. Only the rename winner writes the incident. Either owner must still stop its children if the other won.

| Fault | Required observation |
| --- | --- |
| Guard SIGKILL | Keeper observes exit −9 and acts before budget expires (`guard_lost`). |
| Guard SIGSTOP | Guard is stopped before budget expires. Keeper acts no earlier than its own deadline (`guard_hung`), and the guard exits −9. |
| Keeper SIGKILL | Guard's original timer fires; guard stops the tree and exits 124. |
| Guard freezes after publishing the incident | Keeper loses the rename but still stops the tree. The guard's initial incident stays byte-identical; the keeper reports containment separately. |
| Both SIGKILL | Negative control: all five existing processes survive beyond budget plus grace. `inflight` still refuses another launch. Only then does the test kill and reap them. |

Both owners are single-threaded Linux subreapers. They share the same tree-stop implementation: signal direct children with pidfds, repeatedly collect adopted descendants and require `waitpid` to report no children. The fake worker double-forks, detaches with `setsid`, ignores TERM, fans out to three leaves, and forks a late child on TERM. The test process is an outer subreaper so it can observe the orphaned guard's status. In positive cases it neither signals nor reaps workers; it checks that every recorded PID is gone and that no children remain. The three single-fault cases and the rename race must finish within eight seconds of worker launch.

The original guard-only controls include early worker exit, invalid suspend arguments, a sleeping stand-in for a timed-out suspension, and real native suspension. After `docker restart`, the three positive fault holds, the race, the failed-suspend hold and the native hold must refuse relaunch with one launch and byte-identical incidents. This tests restart, not recreation, crash-safe storage or workflow settlement. No test clears a hold, resumes the city or closes an attempt.

## Limits

The clocks survive the tested single-process faults, not loss or suspension of both owners, process-group or session faults, common code failures, starvation, uninterruptible tasks, arbitrary fork rates or hostile workers. A crash between rename and publication can leave a denying `hold` without a complete incident. The namespace probe attempts `unshare(CLONE_NEWUSER | CLONE_NEWPID)` once in a throwaway child under the same security settings and records the result; it never retries with weaker isolation. This is not a kernel-enforced deadline or a test of live worker integration.

## Native pane mode

`./run pane` starts one fixture city and runs a real Gas City `cursor-smoke` session through a PTY, checking native stop, clean wake, and a keeper kill. Keeper kill has two accepted outcomes: Gas City reaps the tree before the guard deadline (`inflight` remains and relaunch is refused with `refused inflight`), or the guard outlives that and writes a complete hold (relaunch is refused with `refused hold`). Either way the test checks that relaunch is refused and the city stays suspended. Pane mode needs the same image and isolation as the Linux run.
