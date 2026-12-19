# shellcheck shell=bash
# Shared by the disposable rehearsal and its process-snapshot tests.
pilot_worker_pattern='(^|[ /])(cursor-agent|cursor-guard|claude|codex|opencode)([[:space:]]|$)'
pilot_poll_pattern='gc nudge poll .*pilot-(implementer|test-author)'

# A previously enqueued start may leave a poll after the session is closed.
# Only the synthetic seed drain waits; strict observations still reject it.
wait_for_seed_nudge_drain() {
    local snapshot=$1 attempts=$2 rc
    shift 2
    while ((attempts > 0)); do
        "$@" > "$snapshot" || return 1
        rc=0; grep -Eq "$pilot_worker_pattern" "$snapshot" || rc=$?
        if ((rc == 0)); then printf 'seed drain: worker process present\n' >&2; return 1; fi
        ((rc == 1)) || return 1
        rc=0; grep -Eq "$pilot_poll_pattern" "$snapshot" || rc=$?
        case $rc in
            1) return 0 ;;
            0) ;;
            *) return 1 ;;
        esac
        attempts=$((attempts - 1))
        if ((attempts > 0)); then sleep 2 || return 1; fi
    done
    printf 'seed drain: pilot nudge poll did not exit\n' >&2
    return 1
}
