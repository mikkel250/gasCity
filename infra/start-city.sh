#!/bin/sh
set -eu

city=/factory/city
pilot=/factory/pilot
pending=/factory/.city-bootstrap-pending
rig_pending=/factory/.pilot-bootstrap-pending

for tool in git dolt; do
    if ! "$tool" config --global --get user.name >/dev/null 2>&1; then
        "$tool" config --global --add user.name 'Gas City Pilot'
    fi
    if ! "$tool" config --global --get user.email >/dev/null 2>&1; then
        "$tool" config --global --add user.email pilot@example.invalid
    fi
done
if ! git config --global --get beads.role >/dev/null 2>&1; then
    git config --global beads.role maintainer
fi

mkdir -p "$city" "$pilot"
# Gas City 1.5.1 fingerprints CopyFiles before writing these hooks on first use.
for seat in /factory/pilot-seats/test-author /factory/pilot-seats/implementer; do
    mkdir -p "$seat"
    for provider in cursor codex; do
        seed=/opt/factory/gc-$provider-hooks.json
        hooks=$seat/.$provider/hooks.json
        if [ -f "$seed" ] && [ ! -e "$hooks" ] && [ ! -L "$hooks" ]; then
            mkdir -p "${hooks%/*}"
            cp "$seed" "$hooks"
        fi
    done
done
# Only these eight GC hook declarations are trusted, never a blanket hook-trust bypass.
config=$HOME/.codex/config.toml
if [ -f /opt/factory/gc-codex-config.toml ] && [ ! -e "$config" ] && [ ! -L "$config" ]; then
    mkdir -p "$HOME/.codex"
    cp /opt/factory/gc-codex-config.toml "$config"
fi
if ! git -C "$pilot" rev-parse --verify HEAD >/dev/null 2>&1; then
    git -C "$pilot" init --initial-branch=main
    cp /opt/factory/pilot/go.mod /opt/factory/pilot/main.go /opt/factory/pilot/main_test.go "$pilot/"
    # Leave .gitignore out of the frozen source commit; commit it with the rig.
    if [ ! -e "$pilot/.gitignore" ]; then
        cp /opt/factory/pilot/.gitignore "$pilot/.gitignore"
    fi
    git -C "$pilot" add go.mod main.go main_test.go
    GIT_AUTHOR_DATE=2026-12-06T00:00:00Z GIT_COMMITTER_DATE=2026-12-06T00:00:00Z \
        git -C "$pilot" -c user.name='Gas City Pilot' -c user.email='pilot@example.invalid' \
        commit -m 'Seed catalog-code pilot'
fi

if [ ! -f "$city/.gc/factory-bootstrap-complete" ]; then
    if [ -f "$city/city.toml" ]; then
        if [ ! -f "$pending" ]; then
            printf 'Existing city without a bootstrap marker: %s\n' "$city" >&2
            exit 1
        fi
        backup=$(mktemp -d /factory/incomplete-city.XXXXXX)
        mv "$city" "$backup/city"
        printf 'Preserved incomplete city at %s/city\n' "$backup"
    fi
    touch "$pending"
    gc init --from /opt/factory/city-template --no-start \
        --skip-provider-readiness --name first-factory "$city"
    touch "$city/.gc/factory-bootstrap-complete"
fi
rm -f "$pending"

rigs=$(gc --city "$city" rig list --json)
if ! printf '%s\n' "$rigs" | jq -e --arg pilot "$pilot" '.rigs | any(.name == "pilot" and .path == $pilot)' >/dev/null; then
    touch "$rig_pending"
    gc --city "$city" rig add "$pilot" --name pilot --prefix PLT --default-branch main
fi
if [ -f "$rig_pending" ]; then
    # gc/bd may append .beads/* after our exception. Test as if untracked:
    # bd init can already have staged the file, masking a broken ignore rule.
    if git -C "$pilot" check-ignore -q --no-index -- .beads/config.yaml; then
        printf '\n!.beads/config.yaml\n' >> "$pilot/.gitignore"
    fi
    rc=0; git -C "$pilot" check-ignore -q --no-index -- .beads/config.yaml || rc=$?
    if [ "$rc" != 1 ]; then
        echo 'Cannot verify that .beads/config.yaml is trackable after rig registration' >&2
        exit 1
    fi
    git -C "$pilot" add -- .beads/config.yaml .gitignore
    if ! git -C "$pilot" diff --cached --quiet -- .beads/config.yaml .gitignore; then
        git -C "$pilot" commit -m 'Record Gas City rig bootstrap metadata' -- .beads/config.yaml .gitignore
    fi
    rm -f "$rig_pending"
fi

gc supervisor run &
supervisor=$!

shutdown() {
    kill -TERM "$supervisor" 2>/dev/null || true
    wait "$supervisor" || true
}
trap shutdown EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

for _ in $(seq 1 30); do
    kill -0 "$supervisor" 2>/dev/null
    if curl -fsS --max-time 1 http://127.0.0.1:8372/health >/dev/null 2>&1; then
        gc register "$city"
        wait "$supervisor"
        exit $?
    fi
    sleep 1
done

printf 'Gas City supervisor never became ready\n' >&2
exit 1
