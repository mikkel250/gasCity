# First Gas City

This is the bootstrap slice of the [software factory charter](gas_city_software_factory_setup_brief.md). It starts a local Gas City supervisor and registers a disposable pilot rig. Deterministic maintenance still runs, but the stock order that creates model-backed maintenance work is disabled. There is no remote repository or publishing credential.

For the build decisions, clean-host reproduction steps, and verification history, see the [factory setup record](FACTORY_SETUP.md).

## Start and inspect

The Compose default is the [current factory](FACTORY_SETUP.md#current-factory), `gascity-factory-auto-v1`, running the batch image with `auto-pilot-v1` (Cursor Auto, so its results name no model). On a new Linux ARM64 Docker host, [load and verify the qualified image](FACTORY_SETUP.md#load-the-image-on-a-new-host) before running these commands. Compose does not build or pull it. Do not run the stock build against existing factory volumes. To replace the factory, follow the [fresh-volume procedure](PILOT_RUNBOOK.md#option-c-and-composer-profile-fresh-volumes) and the [backup policy](docs/OPERATOR_POLICY.md).

On the existing factory, read the [restart precautions](PILOT_RUNBOOK.md#restart-or-rehearse) before `up`; Compose may recreate the controller.

```sh
docker compose up -d --wait --wait-timeout 180
docker compose exec city gc cities
docker compose exec city gc --city /factory/city status
docker compose exec city gc --city /factory/city rig list
docker compose exec -w /factory/pilot city go test ./...
```

`infra/install-tools.sh` pins and checksums the Gas City, Beads, Dolt, and Cursor CLI archives for Linux ARM64 and AMD64. The Go base image is pinned by digest. No services are exposed on host ports, and the container runs as a non-root user without mounts from your host home or access to the Docker socket.

`city/` and `pilot/` are image inputs. The first boot snapshots them into the `city-data` volume and records a clean local baseline for the pilot. Later boots preserve the running city config, rig, and Beads data; rebuilding the image does not overwrite that state. `city-home` holds the supervisor registry and, after sign-in, container-local Cursor credentials. Stopping the Compose service stops its controller; it is not a substitute for native city suspension. See the [runbook](PILOT_RUNBOOK.md) for dispatch and session controls. On a new cloud host, use fresh volumes and sign in there separately.

## Connect Composer

These are fresh-account setup and smoke-test commands. Each smoke test sends one real model request on the included allowance.

Sign in inside the container with your existing account. Open the URL printed by the CLI in your browser and finish the flow without copying your Mac's credential files into the container.

```sh
docker compose exec -e NO_OPEN_BROWSER=1 city cursor-agent login
docker compose exec city cursor-agent status
docker compose exec city cursor-agent models | grep '^composer-2.5 '
```

After confirming the account is using included allowance with no paid overage, run a single read-only probe:

```sh
docker compose exec -T -w /factory/pilot city \
  cursor-agent --print --mode ask --model composer-2.5 \
  --output-format stream-json --trust 'Reply with exactly FACTORY_SMOKE_OK. Do not use any tools.'
```

Check the result and any model metadata in the output; the requested model flag alone does not prove which model served the request.

To try the same probe through Gas City, run this from a terminal in the repo:

```sh
docker compose exec -w /factory/city city gc session new cursor-smoke --alias composer-smoke --title "Composer smoke test"
```

The current factory's template asks for `auto`, not `composer-2.5`. It submits the read-only prompt on startup; look for `FACTORY_SMOKE_OK`. On Gas City 1.5.1, the template's `max_active_sessions = 0` disables automatic pool workers but still allows this manual chat. The city-wide cap is unchanged. To end the smoke test, close the session from another terminal:

```sh
docker compose exec -w /factory/city city gc session close composer-smoke
```

## Run the pilot workflow

Follow the [pilot runbook](PILOT_RUNBOOK.md) to prepare a run, launch its two sequential roles, inspect the checks, and review the local diff. Launch is explicit; starting the city doesn’t start the pilot.
