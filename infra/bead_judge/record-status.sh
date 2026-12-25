#!/bin/sh
# Used by judge.py as `go test -exec`. Records how the test binary ended, because
# go test reports a failed assertion (1) and a panic (2) the same way.
statuses=$1
shift
"$@"
status=$?
echo "$status" >>"$statuses" || exit 125
exit "$status"
