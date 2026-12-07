#!/bin/sh
set -eu

gc_version=1.5.1
bd_version=1.3.2
dolt_version=2.6.0
cursor_version=2026.11.11-043ef28
arch=$1

case "$arch" in
    amd64)
        cursor_arch=x64
        gc_sha=3a405a5455eb6216f7f65d4516a614e4913d83bc8964df8800e0533ab2d40044
        bd_sha=c6ea3281f6ff82628351b2d0967c9eb85862c8a0ec0ebc24e63e645c8b02462e
        dolt_sha=a8d4c2e2e94b85fd3592cb80748044f846ccfd03d25a536ed1f754baf7da6401
        cursor_sha=5d82bd6e6f090b1804b8284fdc68050f0d588183cafc9d78365379e218ed650c
        ;;
    arm64)
        cursor_arch=arm64
        gc_sha=e75083c01562b1a66cb1931c336139693f51effa0e48dc91c402556bddf50e72
        bd_sha=39b34a1246b7216031a98ae838c785a7dbba29cf9f50f109114ac462a4b85e7c
        dolt_sha=6ca5cba6af38e6b52acd66fa23471e392f054f6bd15c0004498c491b9ba6ecde
        cursor_sha=e8199ea0b184c5985f1c7ecd8b1a43ea85d4e51367b12d0be70ec3d9dd354345
        ;;
    *)
        printf 'Unsupported toolchain architecture: %s\n' "$arch" >&2
        exit 1
        ;;
esac

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

fetch() {
    curl -fsSL --retry 3 "$1" -o "$tmp/release.tar.gz"
    printf '%s  %s\n' "$2" "$tmp/release.tar.gz" | sha256sum --check
}

fetch "https://github.com/gastownhall/gascity/releases/download/v$gc_version/gascity_${gc_version}_linux_$arch.tar.gz" "$gc_sha"
tar -xzf "$tmp/release.tar.gz" -C "$tmp" gc
install -m 0755 "$tmp/gc" /usr/local/bin/gc

fetch "https://github.com/gastownhall/beads/releases/download/v$bd_version/beads_${bd_version}_linux_$arch.tar.gz" "$bd_sha"
tar -xzf "$tmp/release.tar.gz" -C "$tmp" bd
install -m 0755 "$tmp/bd" /usr/local/bin/bd

fetch "https://github.com/dolthub/dolt/releases/download/v$dolt_version/dolt-linux-$arch.tar.gz" "$dolt_sha"
tar -xzf "$tmp/release.tar.gz" -C "$tmp" "dolt-linux-$arch/bin/dolt"
install -m 0755 "$tmp/dolt-linux-$arch/bin/dolt" /usr/local/bin/dolt

fetch "https://downloads.cursor.com/lab/$cursor_version/linux/$cursor_arch/agent-cli-package.tar.gz" "$cursor_sha"
install -d /opt/cursor-agent
tar -xzf "$tmp/release.tar.gz" --strip-components=1 -C /opt/cursor-agent
ln -s /opt/cursor-agent/cursor-agent /usr/local/bin/cursor-agent
