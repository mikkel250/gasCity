#!/usr/bin/env bash
# go and gofmt in every kind of shell a worker CLI may start, as the worker's user. Offline, no model:
#   infra/tests/go-in-worker-shells.sh IMAGE...
# The Cursor CLI runs commands in a login shell, where /etc/profile replaces the container's PATH.
set -euo pipefail

[[ $# -gt 0 ]] || { echo "usage: $0 IMAGE..." >&2; exit 2; }
for image in "$@"; do
    # shellcheck disable=SC2016
    docker run --rm -i --network none --pull never --cap-drop ALL --security-opt no-new-privileges:true \
        --entrypoint bash "$image" -s <<'IN_IMAGE' || { echo "FAIL $image" >&2; exit 1; }
set -euo pipefail
fail() { echo "$*" >&2; exit 1; }
cd /tmp
[[ $(id -u) == 10001 ]] || fail "not the worker's user: $(id -u)"
printf 'package main\nfunc main() { }\n' > unformatted.go
gate=$(PATH=/usr/local/go/bin:$PATH command -v go)
[[ $gate == /usr/local/go/bin/go ]] || fail "the gates' PATH finds go at $gate"
# The last two start from the PATH a login shell leaves, as a shell inside the CLI's own does.
reset=$(env -i HOME="$HOME" bash -lc 'echo "$PATH"')
for shell in 'bash -c' 'bash -lc' 'bash -ic' 'bash -lic' 'sh -c' 'sh -lc' \
    "env PATH=$reset bash -c" "env PATH=$reset bash -ic"; do
    for tool in go gofmt; do
        found=$($shell "command -v $tool" 2>/dev/null </dev/null) || fail "$shell finds no $tool"
        [[ $(readlink -f "$found") == "/usr/local/go/bin/$tool" ]] || fail "$shell finds another $tool: $found"
        [[ ! -w $found && ! -w ${found%/*} ]] || fail "the worker can write $found"
    done
    [[ $($shell 'go env GOROOT' 2>/dev/null </dev/null) == /usr/local/go ]] || fail "$shell: go does not run from /usr/local/go"
    [[ $($shell 'gofmt -l unformatted.go' 2>/dev/null </dev/null) == unformatted.go ]] || fail "$shell: gofmt does not run"
done
IN_IMAGE
done
echo "PASS go and gofmt resolve to /usr/local/go/bin in every shell of $# image(s)"
