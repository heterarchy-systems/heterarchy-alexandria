# Local Alexandria Swarm

`swarm.yml` runs the backend and PostgreSQL on the node that owns the
existing volumes and Vault. The backend runs the PostgreSQL-backed maintenance
queue in-process. Keep one replica per service.
The local HAProxy container attaches to `alexandria_internal` and publishes
`127.0.0.1:8000`. The Swarm services use the overlay network for internal traffic.

The local cutover directory contains `deployment.env`, which records image
references, bind paths, node ID and the Docker settings secret version.
For initial setup, source that file in Bash from the repository root, then use:

```bash
docker stack deploy --resolve-image never -c deploy/swarm.yml alexandria
docker stack services alexandria
curl -fsS http://127.0.0.1:8000/health/ready
```

## Release and deploy

The application version is `project.version` in
[`backend/pyproject.toml`](../backend/pyproject.toml). Update it and
`backend/uv.lock` together with `uv lock --project backend`. A matching
`container-vX.Y.Z` tag on a commit from `main` runs repository CI and
publishes `ghcr.io/heterarchy-systems/heterarchy-alexandria:X.Y.Z` and
`latest` to Private GHCR after testing the ARM64 image. Published numeric
versions are immutable.

For the first release, once the release changes are on `main`:

```bash
git fetch origin main
git tag -a container-v0.1.0 origin/main -m 'Alexandria 0.1.0'
git push origin refs/tags/container-v0.1.0
```

On the Mac, authenticate Docker to GHCR with package read access and select
the version to deploy:

```bash
./deploy/release.sh 0.1.0
```

Before migrating from the separate maintenance worker, pause job submission
and wait for queued and running jobs to finish. Check that the backend settings
include the intended maintenance limits. The old worker still uses its existing
shutdown grace period.

Older images supplied defaults for settings that newer images require
explicitly. When migrating an existing installation, preserve the old
effective values in the backend settings before updating the image. If the
values were added directly to the Swarm service during migration, include them
in the backend settings source before reapplying the full stack definition.

The release script stops the legacy worker before updating the backend by
digest. It checks backend readiness through the existing ingress and restores
the prior backend before restarting the legacy worker if the rollout fails.
After a successful cutover, the legacy worker stays at zero replicas until
retired from the stack. Images with a different Alembic head require a
separately backed-up migration before deployment.

The updated backend has a 120-second shutdown grace period. It stops taking
new jobs and waits for admitted work to publish its result. A job that survives
past the grace period can require operator review after a forced stop.

## Local ingress and recovery

To bring up or recover the existing Swarm services and local HAProxy ingress in
dependency order (restoring a pruned local image tag or pulling the ingress
image when needed):

```bash
make swarm_up
```

To force-restart all Swarm services (`postgres`, `backend`) and
recreate `alexandria-swarm-ingress`:

```bash
make swarm_restart
```

If the ingress container needs to be recreated manually, use the saved image reference:

```bash
docker run --pull=never -d --name alexandria-swarm-ingress --restart unless-stopped \
  --network alexandria_internal --publish 127.0.0.1:8000:8000 \
  --mount "type=bind,source=$PWD/deploy/swarm-ingress.cfg,target=/usr/local/etc/haproxy/haproxy.cfg,readonly" \
  "$ALEXANDRIA_SWARM_INGRESS_IMAGE"
```

The PostgreSQL backup and restore-drill scripts find the current task by
service name. The cutover backup also contains PostgreSQL, Vault and
app-data archives with a checksum manifest.

To return to Compose, prepare a configuration that uses the existing volumes
and Vault. Stop the ingress container, remove the `alexandria` stack, and wait
for all its tasks to exit before recreating the Compose containers. Start
PostgreSQL first and wait for its health check before starting the backend.
