#!/bin/sh
set -eu

gc_version=1.5.1
bd_version=1.3.2
dolt_version=2.6.0
cursor_version=2026.11.11-043ef28
claude_version=2.1.351
codex_version=0.180.0
arch=$1
mode=${2:-factory}

case "$arch" in
    amd64)
        codex_arch=x86_64
        codex_archive_sha=2cb8bcc392ab7d5a18e767bbd7350fbd88d499ada25d6ba7baaf33dc10b70cb2
        codex_sha=046cfe6da4cb02263537141873d63f8a7b457062aabc4a47d99a08c37ccec51b
        release_arch=x64
        gc_sha=3a405a5455eb6216f7f65d4516a614e4913d83bc8964df8800e0533ab2d40044
        bd_sha=c6ea3281f6ff82628351b2d0967c9eb85862c8a0ec0ebc24e63e645c8b02462e
        dolt_sha=a8d4c2e2e94b85fd3592cb80748044f846ccfd03d25a536ed1f754baf7da6401
        cursor_sha=5d82bd6e6f090b1804b8284fdc68050f0d588183cafc9d78365379e218ed650c
        # Anthropic's 2.1.351 manifest.json, platforms.linux-x64.checksum
        claude_sha=cfd667c3c11e5d8678bc2230a69553bd3941332fb163b201dca7187584440850
        ;;
    arm64)
        codex_arch=aarch64
        codex_archive_sha=bb96fb69894e0047233cb116a231cb14048c48245dd3a78cc4133925e5c580d8
        codex_sha=d18547f82cd1c96d6610efd397cf313a64da3803bc2ee037fe20002ff65d624e
        release_arch=arm64
        gc_sha=e75083c01562b1a66cb1931c336139693f51effa0e48dc91c402556bddf50e72
        bd_sha=39b34a1246b7216031a98ae838c785a7dbba29cf9f50f109114ac462a4b85e7c
        dolt_sha=6ca5cba6af38e6b52acd66fa23471e392f054f6bd15c0004498c491b9ba6ecde
        cursor_sha=e8199ea0b184c5985f1c7ecd8b1a43ea85d4e51367b12d0be70ec3d9dd354345
        # Anthropic's 2.1.351 manifest.json, platforms.linux-arm64.checksum
        claude_sha=32892dd1415644a5d5ddf9ff3ff0a362ae8f33d93f35a6bbd01abbe520e3b8d9
        ;;
    *)
        printf 'Unsupported toolchain architecture: %s\n' "$arch" >&2
        exit 1
        ;;
esac

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

case "$mode" in
    codex)
        # Release codex-package_SHA256SUMS pins the archive. Also pin bin/codex for offline image assembly.
        (cd "$tmp" &&
            curl -q --proto '=https' -fsSL --retry 3 \
                "https://github.com/openai/codex/releases/download/rust-v$codex_version/codex-package-$codex_arch-unknown-linux-musl.tar.gz" -o codex.tar.gz &&
            printf '%s  codex.tar.gz\n' "$codex_archive_sha" | sha256sum --check &&
            tar -xzf codex.tar.gz bin/codex &&
            printf '%s  bin/codex\n' "$codex_sha" | sha256sum --check)
        install -d /opt/codex
        install -m 0755 "$tmp/bin/codex" /opt/codex/codex
        exit 0
        ;;
    claude)
        (cd "$tmp" &&
            curl -q --proto '=https' -fsSL --retry 3 \
                "https://downloads.claude.ai/claude-code-releases/$claude_version/linux-$release_arch/claude" -o claude &&
            printf '%s  claude\n' "$claude_sha" | sha256sum --check)
        install -d /opt/claude
        install -m 0755 "$tmp/claude" /opt/claude/claude
        exit 0
        ;;
    factory) ;;
    *) printf 'Unsupported toolchain mode: %s\n' "$mode" >&2; exit 1 ;;
esac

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

fetch "https://downloads.cursor.com/lab/$cursor_version/linux/$release_arch/agent-cli-package.tar.gz" "$cursor_sha"
install -d /opt/cursor-agent
tar -xzf "$tmp/release.tar.gz" --strip-components=1 -C /opt/cursor-agent
ln -s /opt/cursor-agent/cursor-agent /usr/local/bin/cursor-agent
