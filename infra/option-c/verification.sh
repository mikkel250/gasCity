# Variables such as city, tools and repo come from the sourcing launcher.
# shellcheck shell=bash disable=SC2154
# Sourced only by the Option C launcher.
gate_pack=/opt/factory/pilot-gates

# Hash an explicit set of pilot inputs,
# not runtime files or worker output. A missing/unreadable input fails closed.
config_hash() (
    cd "$city" || return 1
    local file files=(city.toml pack.toml
        agents/pilot-{test-author,implementer}/{agent.toml,prompt.md}
        "$tools"/{check,pilot-run,verification.sh,cursor-guard,superpowers-revision,catalog-v1.json}
        "$gate_pack"/pack.toml "$gate_pack"/formulas/{catalog-whitespace,catalog-cli}.formula.toml
        "$gate_pack"/assets/pilot/check-{red,green}
        /opt/factory/skills/test-driven-development/{SKILL.md,writing-good-tests.md}
        /opt/factory/skills/verification-before-completion/SKILL.md)
    for file in "${files[@]}"; do
        [[ -f $file && ! -L $file ]] || { printf 'invalid config input: %s\n' "$file" >&2; return 1; }
    done
    sha256sum -- "${files[@]}" | sha256sum | cut -d ' ' -f 1
)

# An existing volume is not silently migrated. Refuse to prepare or cook a
# workflow with the old gate paths or stale skill instructions.
option_c_layout_matches() {
    local file
    for file in agents/pilot-{test-author,implementer}/prompt.md; do
        cmp -s -- "/opt/factory/city-template/$file" "$city/$file" ||
            { printf 'Option C template mismatch: %s\n' "$file" >&2; return 1; }
    done
    (cd "$city" && timeout -k 2 15 gc formula list --json) | jq -e --arg pack "$gate_pack" '
        .ok and ([.formulas[] | select(.name == "catalog-cli" or .name == "catalog-whitespace") |
            [.name, .source]] | sort) ==
        [["catalog-cli", $pack + "/formulas/catalog-cli.formula.toml"],
         ["catalog-whitespace", $pack + "/formulas/catalog-whitespace.formula.toml"]]' >/dev/null ||
        { printf 'pilot formulas do not resolve to the protected pack\n' >&2; return 1; }
}

require_option_c_layout() {
    option_c_layout_matches || fail "Option C layout not in use; no workflow dispatched"
}

manifest_matches_config() {
    jq -es --arg run "$id" --arg hash "$1" '
        length == 1 and (.[0] | .run == $run and .config_sha256 == $hash)' "$dir/manifest.json" >/dev/null
}

main_ref() {
    git -C "$repo" show-ref --verify --hash refs/heads/main
}

verify_completion() {
    local snapshot expected_hash main hash
    snapshot=$(jq -ces --arg run "$id" '
        select(length == 1) | .[0].pre_launch | objects |
        select(.run == $run and (.main | strings | test("\\A[0-9a-f]{40}\\z")) and
            (.config_sha256 | strings | test("\\A[0-9a-f]{64}\\z")))' "$dir/dispatch.json") ||
        die "missing or invalid pre-launch snapshot for $id; status shows unverified workflow state"
    expected_hash=$(jq -er .config_sha256 <<<"$snapshot")
    manifest_matches_config "$expected_hash" || die "prepared config_sha256 disagrees with launch snapshot for $id"
    main=$(main_ref) || die "could not read current refs/heads/main for $id"
    jq -e --arg main "$main" '.main == $main' <<<"$snapshot" >/dev/null ||
        die "main changed since launch for $id (found $main)"
    hash=$(config_hash) || die "could not compute current config_sha256 for $id"
    jq -e --arg hash "$hash" '.config_sha256 == $hash' <<<"$snapshot" >/dev/null ||
        die "configuration changed since launch for $id (expected $expected_hash, found $hash)"
    option_c_layout_matches || die "Option C layout no longer in use for $id"
}

# Re-run the root-owned green gate on the implementation worktree so review and
# wait cannot trust a factory-writable green.json commit without a fresh check.
verify_green_gate() {
    local worktree head commit
    worktree=$dir/implementation
    [[ -e $worktree/.git ]] || die "missing implementation worktree for $id"
    (
        cd "$worktree" || exit 1
        "$gate_pack/assets/pilot/check-green"
    ) || die "green gate rejected implementation worktree for $id"
    commit=$(jq -er 'select(.result == "pass") | .commit' "$dir/artifacts/green.json") ||
        die "green gate did not record a passing commit for $id"
    head=$(git -C "$worktree" rev-parse HEAD) ||
        die "could not read implementation worktree HEAD for $id"
    [[ $commit == "$head" ]] ||
        die "green.json commit disagrees with implementation worktree for $id"
    jq -e --arg head "$head" '.commit == $head and .result == "pass"' \
        "$dir/artifacts/green.json" >/dev/null ||
        die "green gate artifact disagrees with implementation HEAD for $id"
}
