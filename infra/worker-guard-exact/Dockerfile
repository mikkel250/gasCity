# Build only with build-images.sh. The local base tag is checked against the
# running city's prior image ID before the build and by layer ancestry after it.
FROM gascity-factory-city:latest AS rollback
COPY --chown=0:0 --chmod=0755 pilot-run.preimage /opt/factory/pilot-workflow/pilot-run

FROM rollback AS candidate
COPY --chown=0:0 --chmod=0755 pilot-run cursor-guard /opt/factory/pilot-workflow/
