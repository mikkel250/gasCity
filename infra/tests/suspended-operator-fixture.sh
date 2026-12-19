# Variables such as log, data, home and phase are shared with the sourcing harness.
# shellcheck shell=bash disable=SC2034,SC2154
# Sourced only by the disposable suspended rollout harness. No target arguments.
# shellcheck source=infra/operator/suspended-rollout-checks.sh
source infra/operator/suspended-rollout-checks.sh

operator_running() {
    rollout_exec desktop-linux "$cid" "$@"
}

operator_probe() {
    local image=$1 mode=$2 rw=$3
    shift 3
    if [[ $mode == stopped ]]; then
        job "$image" "$rw" 40 bash -euc 'mkdir -m 700 "$HOME"; exec "$@"' _ \
            python3 -I -c "$operator_probe_source" "$@"
    else
        operator_running python3 -I -c "$operator_probe_source" "$@"
    fi
}

operator_store() {
    local image=$1 mode=$2
    if [[ $mode == stopped && ${operator_fail_store:-0} == 1 ]]; then
        job "$image" true 40 bash -c 'exit 19' </dev/null
    else
        operator_probe "$image" "$mode" true --store-digest </dev/null
    fi
}

operator_point() {
    local image=$1 layout=$2 mode=$3 first=$log/$4
    local head=$previous_head store_rc=0 files_rc=0 journal_rc=0
    local files=(--files "$layout")
    if [[ $layout == migrated ]]; then files+=("$operator_pair_source"); fi
    operator_probe "$image" "$mode" false "${files[@]}" < "$operator_prior" > "$first.files-before" || return 1
    if [[ $mode == running ]]; then head=$(operator_running gc events --seq </dev/null) || return 1; fi
    operator_probe "$image" "$mode" false --journal "$operator_projector" "$operator_anchor" \
        < "$operator_prior" > "$first.events-before" || return 1
    rollout_event_range "$mode" "$operator_anchor" "$head" "$previous_events" "$first.events-before" > "$first.head-before" || return 1
    operator_store "$image" "$mode" > "$first.store" || store_rc=$?
    if ((store_rc == 124 || store_rc == 137)); then return "$store_rc"; fi
    if [[ $mode == stopped ]] && ! quiescent_volumes; then
        ((store_rc != 0)) && return "$store_rc"
        return 125
    fi
    operator_probe "$image" "$mode" false "${files[@]}" < "$operator_prior" > "$first.files-after" || files_rc=$?
    if ((files_rc == 124 || files_rc == 137)); then return "$files_rc"; fi
    if [[ $mode == running ]]; then head=$(operator_running gc events --seq </dev/null) || journal_rc=$?; fi
    if ((journal_rc == 0)); then
        operator_probe "$image" "$mode" false --journal "$operator_projector" "$operator_anchor" \
            < "$operator_prior" > "$first.events" || journal_rc=$?
    fi
    if ((journal_rc == 0)); then
        rollout_event_range "$mode" "$operator_anchor" "$head" "$first.events-before" "$first.events" > "$first.head" || journal_rc=$?
    fi
    ((store_rc == 0)) || return "$store_rc"
    ((files_rc == 0 && journal_rc == 0)) || return 1
    cmp "$first.files-before" "$first.files-after" || return 1
    if [[ $mode == stopped ]]; then cmp "$first.events-before" "$first.events" || return 1; fi
    jq -es '[.[] | .provider_digest? | select(type=="string")] | select(length==1)' \
        "$first.files-after" > "$first.provider" || return 1
    jq -es 'map(select(.check=="filesystem-runs")) | select(length==1) | .[0] | select(has("launch_lock"))' \
        "$first.files-after" > "$first.runs" || return 1
    if [[ -n $store_baseline ]]; then
        rollout_match_store "$store_baseline" "$first.store" || return 1
        cmp "$log/pre-start.provider" "$first.provider" || return 1
        cmp "$log/pre-start.runs" "$first.runs" || return 1
    fi
    if [[ $mode == running && $layout == migrated ]]; then
        shasum -a 256 -c "$log/operator.guard.sha256" >/dev/null || return 1
        operator_running python3 -I -c "$operator_pair_source" verify-migrated < "$backup" > "$first.pair" || return 1
        jq -e '.action=="verify-migrated" and .state=="migrated"' "$first.pair" >/dev/null || return 1
    fi
    previous_head=$head
    previous_events=$first.events
}

operator_seed_prior() {
    operator_running python3 -I -c '
import hashlib, json, sys

ns = {"__name__": "fixture_probe"}
exec(sys.argv[1], ns)
file_entry = ns["file_entry"]
city, runs = ns["city"], ns["runs"]
protected = ns["load_managed_paths"](sys.argv[2]) | {
    "city.toml", "agents/pilot-test-author/agent.toml", "agents/pilot-implementer/agent.toml",
    "assets/pilot/check-red", "assets/pilot/check-green", "packs.lock",
}
# Exercise file receipts without dispatching or adding a fake workflow to the store.
name, root, formula = "run-fixture", "ff-fixture", "catalog-cli"
run = runs / name
(run / "artifacts").mkdir(parents=True)
lock = runs / "launch.lock"
with lock.open("x"):
    pass
files = {
    "manifest.json": dict(run=name, formula=formula),
    "dispatch.json": dict(ok=True, success=True, method="formula", formula=formula, workflow_id=root, bead_id=root),
    "artifacts/red.json": dict(result="pass"),
    "artifacts/green.json": dict(result="pass"),
}
for rel, content in files.items():
    (run / rel).write_text(json.dumps(content) + "\n")
record = dict(run=name, kind="sling", root=root, formula=formula,
              files={rel:file_entry(run / rel) for rel in files})
journal = (city / ".gc/events.jsonl").read_bytes()
assert journal.endswith(b"\n")
json.dump(dict(protected={f:file_entry(city / f) for f in sorted(protected)},
               installation_config=file_entry(city / "city.toml"),
               bootstrap=file_entry(city / ".gc/factory-bootstrap-complete"),
               suspension=file_entry(city / ".gc/runtime/suspension-state.json"),
               journal=dict(records=len(journal.splitlines()), sha256=hashlib.sha256(journal).hexdigest()),
               runs=[record], launch_lock=file_entry(lock), rigs={"total":2},
               refs={"HEAD":sys.argv[3], "refs/heads/main":sys.argv[4]}), sys.stdout)
' "$operator_probe_source" "$operator_pair_source" "$pilot_head" "$pilot_main" </dev/null > "$operator_prior"
}

operator_fixture() {
    local operator_probe_source operator_projector operator_pair_source operator_prior operator_anchor previous_head previous_events
    local store_baseline='' bead ref accepted_events rejected_id
    operator_probe_source=$(<infra/operator/live-stopped-preflight-probe.py)
    operator_projector=$(<infra/option-c/suspended-event-project.py)
    operator_pair_source=$(<infra/option-c/config-pair.py)
    fixture operator
    operator_prior=$log/guarded-expected.json
    stock_baseline empty
    phase=operator-seed
    guarded_start
    gc_test bd create 'Closed non-root fixture record' --json > "$log/bead-create.json"
    bead=$(jq -er 'if type=="array" and length==1 then .[0].id else .id end | select(type=="string" and length>0)' "$log/bead-create.json")
    gc_test bd close "$bead" --json > "$log/bead-close.json"
    operator_seed_prior
    operator_anchor=$(operator_running gc events --seq </dev/null)
    previous_head=$operator_anchor
    [[ $operator_anchor =~ ^[0-9]+$ ]]
    operator_probe "$guarded_baseline" running false --journal "$operator_projector" "$operator_anchor" \
        < "$operator_prior" > "$log/anchor.events"
    suspended_event_range running "$operator_anchor" "$previous_head" "$log/anchor.events" > "$log/anchor.head"
    previous_events=$log/anchor.events
    stop_controller

    phase=operator-guarded
    create_controller "$guarded_baseline"
    expect_exit 1 not-started rollout_ready desktop-linux "$cid" 1
    grep -Fq 'controller not running' "$log/not-started.err"
    controller_matches "$cid" "$guarded_baseline" "$data" "$home" >/dev/null
    operator_point "$guarded_baseline" guarded stopped pre-start
    jq -e '.count==1 and (.launch_lock.sha256 | test("^[0-9a-f]{64}$"))' "$log/pre-start.runs" >/dev/null
    store_baseline=$log/pre-start.store
    jq -e '.sessions==0 and .closed_beads>=1 and .roots==0' "$store_baseline" > "$log/pre-start.counts-ok"
    start_controller "$guarded_baseline"
    rollout_ready desktop-linux "$cid" 180 > "$log/guarded.health"
    operator_point "$guarded_baseline" guarded running guarded-first
    sleep 35
    operator_point "$guarded_baseline" guarded running guarded-last
    stop_controller
    operator_point "$guarded_baseline" guarded stopped guarded-stop
    backup=$log/operator.guard.private.json
    pair "$guarded_baseline" backup </dev/null > "$backup"
    shasum -a 256 "$backup" > "$log/operator.guard.sha256"
    pair "$guarded_baseline" verify-guarded < "$backup" > "$log/initial.pair"

    phase=operator-candidate
    shasum -a 256 -c "$log/operator.guard.sha256"
    pair "$profile_candidate" install < "$backup" > "$log/candidate.install"
    create_controller "$profile_candidate"
    pair "$profile_candidate" verify-migrated < "$backup" > "$log/candidate.pair"
    expect_exit 1 wrong-layout operator_probe "$profile_candidate" stopped false --files guarded < "$operator_prior"
    grep -Eq 'guarded preimage differs|FileNotFoundError' "$log/wrong-layout.err"
    operator_point "$profile_candidate" migrated stopped candidate-prestart
    pair "$profile_candidate" verify-migrated < "$backup" > "$log/candidate.pair-after-probe"
    start_controller "$profile_candidate"
    rollout_ready desktop-linux "$cid" 180 > "$log/candidate.health"
    formula_paths "$gate_pack" "$log/operator-candidate.formulas"
    profile_inputs "$log/operator-candidate.protected-sha"
    operator_point "$profile_candidate" migrated running candidate-first
    sleep 35
    operator_point "$profile_candidate" migrated running candidate-last
    stop_controller
    operator_point "$profile_candidate" migrated stopped candidate-stop

    phase=operator-rollback
    shasum -a 256 -c "$log/operator.guard.sha256"
    pair "$profile_candidate" verify-migrated < "$backup" > "$log/candidate.prereverse"
    pair "$guarded_baseline" rollback < "$backup" > "$log/rollback.restore"
    create_controller "$guarded_baseline"
    pair "$guarded_baseline" verify-guarded < "$backup" > "$log/rollback.pair"
    operator_point "$guarded_baseline" guarded stopped rollback-prestart
    pair "$guarded_baseline" verify-guarded < "$backup" > "$log/rollback.pair-after-probe"
    start_controller "$guarded_baseline"
    rollout_ready desktop-linux "$cid" 180 > "$log/rollback.health"
    operator_point "$guarded_baseline" guarded running rollback-first
    sleep 35
    operator_point "$guarded_baseline" guarded running rollback-last
    stop_controller
    operator_point "$guarded_baseline" guarded stopped rollback-stop
    pair "$guarded_baseline" verify-guarded < "$backup" > "$log/final.pair"

    phase=operator-refusals
    # Detached artifacts only: mutate a projected event but not the journal.
    ref=$(<"$log/rollback-stop.head")
    jq -c --argjson seq "$ref" 'if .seq==$seq then .type="fixture.unexpected" else . end' \
        "$previous_events" > "$log/unexpected.events"
    expect_exit 1 unfamiliar-event rollout_event_range stopped "$operator_anchor" "$previous_head" \
        "$log/anchor.events" "$log/unexpected.events"
    jq -c --argjson seq "$((operator_anchor + 1))" 'select(.seq!=$seq)' "$previous_events" > "$log/gap.events"
    expect_exit 1 journal-gap rollout_event_range stopped "$operator_anchor" "$previous_head" \
        "$log/anchor.events" "$log/gap.events"
    accepted_events=$previous_events
    operator_fail_store=1 expect_exit 19 failed-store operator_point "$guarded_baseline" guarded stopped store-rc19
    [[ $previous_events == "$accepted_events" ]]
    cmp "$log/store-rc19.files-before" "$log/store-rc19.files-after"
    cmp "$log/store-rc19.events-before" "$log/store-rc19.events"
    [[ -s $log/store-rc19.head && ! -s $log/store-rc19.store ]]

    # Disposable-only fault after a real start. Do not reverse or restart it.
    shasum -a 256 -c "$log/operator.guard.sha256"
    pair "$profile_candidate" install < "$backup" > "$log/bad-candidate.install"
    create_controller "$profile_candidate"
    pair "$profile_candidate" verify-migrated < "$backup" > "$log/bad-candidate.prestart"
    start_controller "$profile_candidate"
    rollout_ready desktop-linux "$cid" 180 > "$log/bad-candidate.health"
    rejected_id=$cid
    owned_controller "$rejected_id"
    x sh -euc 'printf "\nfixture prompt drift\n" >> "$1/agents/pilot-test-author/prompt.md"' _ "$city"
    expect_exit 1 running-prompt-drift operator_point "$profile_candidate" migrated running bad-candidate-point
    grep -Fq 'unrecognized managed-file drift: agents/pilot-test-author/prompt.md' "$log/running-prompt-drift.err"
    [[ $previous_events == "$accepted_events" ]]
    owned_controller "$rejected_id"
    "${D[@]}" stop --timeout 45 "$rejected_id" > "$log/rejected.stop"
    "${D[@]}" inspect "$rejected_id" | jq -e --arg id "$rejected_id" --arg image "$profile_candidate" '
        length==1 and (.[0] | .Id==$id and .Image==$image and .State.Status=="exited" and (.State.StartedAt | startswith("0001-") | not))' > "$log/rejected.stopped"
    quiescent_volumes
    cid=  # Preserve the deliberately rejected controller; no late cleanup stops any other ID.

    # Change a closed non-root record on the still-stopped disposable volume.
    job "$profile_candidate" true 40 bash -euc 'mkdir -m 700 "$HOME"; gc --city /factory/city bd update "$1" --title "Changed non-root fixture record" --json' _ "$bead" </dev/null > "$log/bead-update.json"
    operator_probe "$profile_candidate" stopped true --store-digest </dev/null > "$log/drift.store"
    cmp <(jq -cS 'del(.sha256)' "$store_baseline") <(jq -cS 'del(.sha256)' "$log/drift.store")
    expect_exit 1 non-root-drift rollout_match_store "$store_baseline" "$log/drift.store"
    grep -Fq 'full store differs from frozen baseline' "$log/non-root-drift.err"

    # Managed prompt drift is checked by the pairing verifier. The stopped file
    # probe must still refuse drift in an unmanaged protected file on this volume.
    job "$profile_candidate" true 40 bash -euc 'printf "\nfixture unmanaged drift\n" >> /factory/city/assets/pilot/check-red' </dev/null
    expect_exit 1 stopped-unmanaged-drift operator_probe "$profile_candidate" stopped false \
        --files migrated "$operator_pair_source" < "$operator_prior"
    grep -Fq 'guarded preimage differs: assets/pilot/check-red' "$log/stopped-unmanaged-drift.err"
    finish_fixture
    phase=operator-checks-complete
}
