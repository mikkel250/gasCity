#!/bin/sh
# Only the opt-in image uses this entry. Existing volume configuration is never migrated here.
set -eu
city=/factory/city
command=/opt/factory/pilot-workflow/cursor-guard
if [ -f "$city/city.toml" ] && [ -f "$city/.gc/factory-bootstrap-complete" ]; then
    if ! provider=$(timeout -k 2s 15s gc --city "$city" config explain --provider cursor --json) ||
       ! printf '%s\n' "$provider" | jq -e --arg command "$command" '.resolved.command == $command' >/dev/null; then
        printf '%s\n' 'worker-guard image requires the matching provider command in the existing city; refusing to start.' >&2
        exit 1
    fi
else
    # Never let the stock bootstrap recover/reinitialize a partially populated
    # volume here. A fresh factory data directory must actually be empty.
    first_entry=$(find /factory -mindepth 1 -maxdepth 1 -print -quit)
    if [ -n "$first_entry" ]; then
        printf '%s\n' 'worker-guard image found incomplete factory storage; refusing to bootstrap.' >&2
        exit 1
    fi
fi
exec sh /opt/factory/start-city.sh
