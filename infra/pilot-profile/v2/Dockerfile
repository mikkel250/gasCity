# The batch factory image: the pinned Option C image plus whole reviewed files, and nothing else.
# Build it with build-image.sh, which checks the base image ID and stages factory/ from one commit.
ARG BASE
FROM ${BASE}
COPY factory/ /opt/factory/
# Stated, not changed: the base image already runs as this user. The copied files stay root-owned.
USER factory
