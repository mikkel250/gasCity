# shellcheck shell=bash
# Sourced only by pilot-run, which sets city, tools, repo, id, dir and recheck_limit, and has the readers of a
# run directory: evidence, read_manifest (which sets manifest and manifest_sha256) and batch read.
# Everything here reads the image's one active profile.
# shellcheck disable=SC2154
gate_pack=/opt/factory/pilot-gates
profile_path=/opt/factory/profiles/active.json
judging=(/opt/factory/bead_judge /opt/factory/planner)
formulas=(catalog-batch-{1..8} catalog-cli catalog-replay catalog-whitespace)

profile_identity() (
    cd "$city" && python3 -I "$tools/validate-profile.py"
)

record_matches_profile() {
    jq -es --argjson identity "$1" '
        length == 1 and (.[0] | type == "object" and (. + $identity == .))' >/dev/null
}

# Hash an explicit set of pilot inputs, not runtime files or worker output: the launcher, the
# guard, both gates, the judging module with every file it ships, the formulas and the profile.
# A missing, unreadable or unexpected input fails closed.
config_hash() (
    cd "$city" || return 1
    local file stray files=(city.toml pack.toml
        agents/pilot-{test-author,implementer}/{agent.toml,prompt.md}
        "$tools"/{check,flat-test.go,pilot-run,pilot-batch,verification.sh,cursor-guard,batch-stage}
        "$tools"/{superpowers-revision,catalog-v1.json,validate-profile.py}
        "$profile_path" "$gate_pack"/pack.toml "$gate_pack"/assets/pilot/check-{red,green,batch}
        /opt/factory/skills/test-driven-development/{SKILL.md,writing-good-tests.md}
        /opt/factory/skills/verification-before-completion/SKILL.md)
    for file in "${formulas[@]}"; do
        files+=("$gate_pack/formulas/$file.formula.toml")
    done
    # The guard under the name the active profile launches it by, when that is not cursor-guard.
    file=$(jq -er '.provider.command | select(type == "string" and startswith("/"))' "$profile_path") || return 1
    [[ $file == "$tools/cursor-guard" ]] || files+=("$file")
    # The judging module is hashed whole, so a file added to it later cannot go unnoticed.
    stray=$(find "${judging[@]}" ! -type f ! -type d -print -quit) || return 1
    [[ -z $stray ]] || { printf 'invalid config input: %s\n' "$stray" >&2; return 1; }
    while IFS= read -r -d '' file; do
        files+=("$file")
    done < <(find "${judging[@]}" -type f -print0 | LC_ALL=C sort -z)
    for file in "${files[@]}"; do
        [[ -f $file && ! -L $file ]] || { printf 'invalid config input: %s\n' "$file" >&2; return 1; }
    done
    [[ -f /opt/factory/bead_judge/judge.py && -f /opt/factory/planner/preflight.py ]] || return 1
    sha256sum -- "${files[@]}" | sha256sum | cut -d ' ' -f 1
)

# An existing volume is not silently migrated. Refuse to prepare or cook a
# workflow with other gate paths or other worker instructions.
layout_matches() {
    local file expected
    for file in agents/pilot-{test-author,implementer}/prompt.md; do
        cmp -s -- "/opt/factory/city-template/$file" "$city/$file" ||
            { printf 'city template mismatch: %s\n' "$file" >&2; return 1; }
    done
    expected=$(printf '%s\n' "${formulas[@]}" | jq -Rn --arg pack "$gate_pack" \
        '[inputs | [., $pack + "/formulas/" + . + ".formula.toml"]] | sort') || return 1
    (cd "$city" && timeout -k 2 15 gc formula list --json) | jq -e --argjson expected "$expected" '
        .ok and ([.formulas[] | select(.name | test("\\Acatalog-")) | [.name, .source]] | sort) == $expected' >/dev/null ||
        { printf 'pilot formulas do not resolve to the protected pack\n' >&2; return 1; }
}

require_layout() {
    layout_matches || fail "protected pilot layout not in use; no workflow dispatched"
}

manifest_matches_config() {
    jq -es --arg run "$id" --arg hash "$1" '
        length == 1 and (.[0] | .run == $run and .config_sha256 == $hash)' <<<"$manifest" >/dev/null
}

main_ref() {
    # timeout runs a program, not pilot-run's function git, so name the protected Git itself.
    timeout -k 2 15 python3 -I "$tools/pilot-batch" git -C "$repo" show-ref --verify --hash refs/heads/main
}

sha256_of() {
    local sum
    sum=$(sha256sum -- "$1") || return 1
    printf '%s\n' "${sum%% *}"
}

# What a launch binds, read from the prepared manifest: the base, the task or the plan hash and
# bead order, what a replay replays, and the manifest's own hash (gate-audit.md F10).
launch_binding() {
    jq -ces --arg hash "$manifest_sha256" 'select(length == 1) | .[0] |
        select((.base | strings | test("\\A[0-9a-f]{40}\\z"))) |
        {base, manifest_sha256: $hash} +
        if .kind == "batch" then
            select((.plan_sha256 | strings | test("\\A[0-9a-f]{64}\\z")) and (.beads | arrays | length > 0)) |
            {plan_sha256, beads} + (if has("replay") then {replay} else {} end)
        else {task: (.task // "whitespace")} end' <<<"$manifest"
}

# stored_plan_matches RECORD: plan.json still has the bytes whose hash this binding or snapshot names.
stored_plan_matches() {
    local hash
    hash=$(batch read "$dir/plan.json" | jq -er .sha256) || return 1
    jq -e --arg hash "$hash" '.plan_sha256 == $hash' <<<"$1" >/dev/null
}

# stored_spec RECORD: print the hash of spec.md, if it is the spec of the plan that this binding or snapshot names.
stored_spec() {
    batch spec "$dir" "$(jq -er .plan_sha256 <<<"$1")"
}

verify_completion() {
    local snapshot expected_hash main hash identity binding
    snapshot=$(evidence dispatch.json | jq -ces --arg run "$id" '
        select(length == 1) | .[0].pre_launch | objects |
        select(.run == $run and (.main | strings | test("\\A[0-9a-f]{40}\\z")) and
            (.config_sha256 | strings | test("\\A[0-9a-f]{64}\\z")) and
            (.manifest_sha256 | strings | test("\\A[0-9a-f]{64}\\z")))') ||
        die "missing or invalid pre-launch snapshot for $id; status shows unverified workflow state"
    expected_hash=$(jq -er .config_sha256 <<<"$snapshot")
    read_manifest && binding=$(launch_binding) || die "missing or invalid manifest for $id"
    jq -e --argjson binding "$binding" '. + $binding == .' <<<"$snapshot" >/dev/null ||
        die "manifest changed since launch for $id (base, task, plan hash, bead order or another field)"
    if jq -e 'has("plan_sha256")' <<<"$binding" >/dev/null; then
        stored_plan_matches "$snapshot" || die "stored plan is missing or changed since launch for $id"
        stored_spec "$snapshot" >/dev/null || die "stored spec is missing or changed since launch for $id"
    fi
    manifest_matches_config "$expected_hash" || die "prepared config_sha256 disagrees with launch snapshot for $id"
    main=$(main_ref) || die "could not read current refs/heads/main for $id"
    jq -e --arg main "$main" '.main == $main' <<<"$snapshot" >/dev/null ||
        die "main changed since launch for $id (found $main)"
    identity=$(profile_identity) || die "could not validate current pilot profile for $id"
    record_matches_profile "$identity" <<<"$snapshot" || die "profile changed since launch or snapshot is invalid for $id"
    record_matches_profile "$identity" <<<"$manifest" || die "prepared profile disagrees with launch snapshot for $id"
    hash=$(config_hash) || die "could not compute current config_sha256 for $id"
    jq -e --arg hash "$hash" '.config_sha256 == $hash' <<<"$snapshot" >/dev/null ||
        die "configuration changed since launch for $id (expected $expected_hash, found $hash)"
    layout_matches || die "protected pilot layout no longer in use for $id"
}

# Workers can write a single-bead run's green.json, so review and wait rerun the root-owned green
# check on the implementation worktree before they accept it. The rerun keeps its record and test
# log in its own directory: the original evidence must survive, and must name the same commit.
# A batch has no green.json; verify reruns its judging rules instead.
verify_green_gate() {
    local worktree=$dir/implementation recheck reason head commit status=0
    [[ -e $worktree/.git ]] || die "missing implementation worktree for $id"
    # The gate opens this one itself, and would follow a link or wait for a FIFO.
    evidence artifacts/red.json >/dev/null || die "no readable red record for $id"
    recheck=$(mktemp -d "$dir/green-recheck-XXXXXXXX") || die "could not create a green recheck directory for $id"
    # In the background, because a trap runs during `wait` but not during a foreground command. The recheck ends
    # with us, so it needs our own process ID as its parent.
    (cd "$worktree" && exec python3 -I "$tools/pilot-batch" recheck "$recheck" "$recheck_limit" "$$") >&2 &
    wait "$!" || status=$?
    if [[ $status != 0 ]]; then
        # Its own record tells a gate without a verdict from one that refused the commit. The status does not: it is
        # also 3 when the gate never finished.
        reason=$(evidence "${recheck##*/}/green.json" 2>/dev/null |
            jq -er 'select(.result == "infrastructure") | .reason | strings') || reason=
        [[ -z $reason ]] || die "green recheck of $id: $reason"
        die "green gate rejected implementation worktree for $id"
    fi
    head=$(git -C "$worktree" rev-parse HEAD) || die "could not read implementation worktree HEAD for $id"
    commit=$(evidence "${recheck##*/}/green.json" | jq -er 'select(.result == "pass") | .commit') ||
        die "green gate did not record a passing commit for $id"
    [[ $commit == "$head" ]] || die "implementation worktree moved during the green recheck for $id"
    commit=$(evidence artifacts/green.json | jq -er 'select(.result == "pass") | .commit') ||
        die "no passing green record for $id"
    [[ $commit == "$head" ]] || die "green.json commit disagrees with implementation worktree for $id"
}
