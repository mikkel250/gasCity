#!/usr/bin/env python3
"""Summarize Trivy or Semgrep JSON for security-scan.sh and fail closed.

  scan-report.py trivy|semgrep < report.json

Prints one line per finding. Exits 1 on any finding, any scanner error, or a
scan that covered less than the repo is known to contain.
"""
import json
import sys

MIN_TRIVY_TARGETS = 5     # go.mod plus the Dockerfiles under infra/
MIN_SEMGREP_FILES = 50


def trivy(d):
    targets = d.get('Results') or []
    bad = []
    for r in targets:
        for kind in ('Vulnerabilities', 'Misconfigurations', 'Secrets'):
            for x in r.get(kind) or []:
                # Misconfigurations report PASS checks too; vulnerabilities and
                # secrets are findings whatever their status field says.
                if kind != 'Misconfigurations' or x.get('Status') == 'FAIL':
                    rule = x.get('VulnerabilityID') or x.get('ID') or x.get('RuleID')
                    bad.append(f"{x.get('Severity')} {r['Target']} {rule} {x.get('Title', '')}")
    print(f'trivy: {len(targets)} targets, {len(bad)} HIGH/CRITICAL findings')
    for b in bad:
        print(f'  {b}')
    if len(targets) < MIN_TRIVY_TARGETS:
        print(f'trivy: expected at least {MIN_TRIVY_TARGETS} targets')
    return bool(bad) or len(targets) < MIN_TRIVY_TARGETS


def semgrep(d):
    scanned, res, errs = d['paths']['scanned'], d['results'], d.get('errors', [])
    print(f'semgrep: {len(scanned)} files, {len(res)} findings, {len(errs)} errors')
    for r in res:
        print(f"  {r['extra']['severity']} {r['path']}:{r['start']['line']} {r['check_id']}")
    for e in errs:
        print(f"  error: {str(e.get('message', e))[:200]}")
    tests = sum(1 for p in scanned if '/infra/tests/' in p)
    if tests == 0:
        print('semgrep: infra/tests was not scanned')
    if len(scanned) < MIN_SEMGREP_FILES:
        print(f'semgrep: expected at least {MIN_SEMGREP_FILES} files')
    return bool(res or errs) or len(scanned) < MIN_SEMGREP_FILES or tests == 0


if __name__ == '__main__':
    kind = sys.argv[1] if len(sys.argv) == 2 else ''
    if kind not in ('trivy', 'semgrep'):
        sys.exit('usage: scan-report.py trivy|semgrep < report.json')
    try:
        doc = json.load(sys.stdin)
    except ValueError as e:
        print(f'{kind}: no JSON report ({e})')
        sys.exit(1)
    sys.exit(1 if {'trivy': trivy, 'semgrep': semgrep}[kind](doc) else 0)
