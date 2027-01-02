FROM golang:1.27.3-bookworm@sha256:dc0963f32053e4bc451d24d87e3892d42d01021b61f093e98eb95c0352bb84b0 AS factory-base

ARG TARGETARCH
ENV HOME=/home/factory \
    GOTOOLCHAIN=local \
    GC_SUPERVISOR_LOG_TEE=0

RUN apt-get update \
    && apt-get install -y --no-install-recommends jq lsof tmux \
    && rm -rf /var/lib/apt/lists/*

COPY infra/install-tools.sh /tmp/install-tools.sh
RUN sh /tmp/install-tools.sh "$TARGETARCH" && rm /tmp/install-tools.sh

RUN useradd --create-home --uid 10001 --shell /bin/bash factory \
    && install -d -o factory -g factory /factory

COPY city/ /opt/factory/city-template/
COPY pilot/ /opt/factory/pilot/
COPY infra/start-city.sh infra/pilot-profile/v2/gc-cursor-hooks.json /opt/factory/
COPY --chmod=0755 infra/pilot-workflow/ /opt/factory/pilot-workflow/
RUN /opt/factory/pilot-workflow/install-skills \
    && ln -s /opt/factory/pilot-workflow/pilot-run /usr/local/bin/pilot-run \
    && chmod 0755 /opt/factory/city-template/assets/pilot/check-*

USER factory
WORKDIR /factory
CMD ["sh", "/opt/factory/start-city.sh"]

# Opt-in, reviewed pair. Nothing here changes the default Compose target.
FROM factory-base AS worker-guard
USER root
COPY infra/worker-guard.sha256 infra/experimental/cursor-guard infra/experimental/pilot-run-native-cook.patch /tmp/worker-guard/
COPY --chmod=0755 infra/start-worker-guard-city.sh /opt/factory/start-worker-guard-city.sh
RUN set -eu; cd /tmp/worker-guard; \
    p=/opt/factory/pilot-workflow; \
    cp "$p/pilot-run" pilot-run.preimage; \
    sha256sum -c --ignore-missing worker-guard.sha256; \
    cp pilot-run.preimage pilot-run; \
    git apply -p0 pilot-run-native-cook.patch; \
    sha256sum -c worker-guard.sha256; \
    bash -n pilot-run; python3 -I -B -c 'from pathlib import Path; compile(Path("cursor-guard").read_bytes(), "cursor-guard", "exec")'; \
    install -m 0755 pilot-run cursor-guard "$p/"; \
    rm -rf /tmp/worker-guard; \
    seed=/opt/factory/city-template/city.toml; \
    test "$(grep -Fxc '[providers.cursor]' "$seed")" = 1; \
    sed -i '/^\[providers\.cursor\]$/a command = "/opt/factory/pilot-workflow/cursor-guard"' "$seed"
USER factory
CMD ["sh", "/opt/factory/start-worker-guard-city.sh"]

# H2 installs the CLI only. H4 owns profile activation and guarded dispatch.
FROM factory-base AS factory-claude
USER root
ARG TARGETARCH
COPY infra/install-tools.sh /tmp/install-tools.sh
RUN sh /tmp/install-tools.sh "$TARGETARCH" claude && rm /tmp/install-tools.sh
ENV DISABLE_AUTOUPDATER=1
USER factory

# Native CLI source for the offline batch build, not a dispatch image.
FROM factory-base AS factory-codex
USER root
ARG TARGETARCH
COPY infra/install-tools.sh /tmp/install-tools.sh
RUN sh /tmp/install-tools.sh "$TARGETARCH" codex && rm /tmp/install-tools.sh
USER factory

# Keep the non-guarded bootstrap as the implicit build/Compose target.
FROM factory-base AS factory
