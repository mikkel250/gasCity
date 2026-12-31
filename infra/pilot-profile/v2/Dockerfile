# The batch factory image: the pinned Option C image plus whole reviewed files and
# two links to its Go tools, and nothing else.
# Build it with build-image.sh, which checks the base image ID and stages factory/ from one commit.
ARG BASE
FROM ${BASE}
COPY factory/ /opt/factory/
# Links to go and gofmt. The worker CLIs run commands in a login shell, where /etc/profile replaces
# PATH and drops /usr/local/go/bin.
COPY bin/ /usr/local/bin/
# The base image's PATH without /go/bin, which workers can write to. Docker finds the start command and pilot-run on it,
# and Gas City its own tools.
ENV PATH=/usr/local/go/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
# Stated, not changed: the base image already runs as this user. The copied files stay root-owned.
USER factory
