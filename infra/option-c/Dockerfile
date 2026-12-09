# Offline derivative only. The rehearsal verifies this LOCAL tag by ID before
# build and layer ancestry afterward. Do not substitute the default city image.
FROM gascity-worker-guard-exact:20261208-candidate
USER root
COPY --chown=0:0 --chmod=0644 verification.sh /opt/factory/pilot-workflow/verification.sh
COPY layout.patch /tmp/option-c-layout.patch
COPY --chown=0:0 --chmod=0644 pack.toml /opt/factory/pilot-gates/pack.toml
RUN set -eu; cd /opt/factory; \
    printf '%s  %s\n' 85bcbb6cad2683803f46dbc28bc9e399a7185672ed8c2ebd41f6739474c308a7 pilot-workflow/pilot-run | sha256sum -c; \
    git apply --whitespace=error /tmp/option-c-layout.patch; \
    rm /tmp/option-c-layout.patch; \
    bash -n pilot-workflow/pilot-run; bash -n pilot-workflow/verification.sh; \
    mv pilot-workflow/skills skills; \
    chown -R root:root skills; chmod -R go-w skills; \
    mv city-template/formulas city-template/assets pilot-gates/; \
    chown -R root:root pilot-gates; chmod -R go-w pilot-gates; chmod 0755 pilot-gates
USER factory
